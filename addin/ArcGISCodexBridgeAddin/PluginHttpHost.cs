using System.Collections.Concurrent;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace ArcGISCodexBridgeAddin;

/// MCP Streamable HTTP with JSON responses and no unsolicited event stream.
internal sealed class PluginHttpHost : IDisposable
{
    private const int MaxBody = 8 * 1024 * 1024;
    private readonly HttpListener _listener = new();
    private readonly SemaphoreSlim _slots = new(32, 32);
    private readonly ConcurrentDictionary<string, Session> _sessions = new();
    private readonly string _authority;
    private readonly string _nonce = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
    private readonly byte[] _authorization;
    private readonly string _proof;
    private readonly Func<CancellationToken, PluginRuntime> _create;
    private readonly CancellationTokenSource _stop = new();
    private readonly TimeSpan _timeout;
    private readonly object _sessionLock = new();

    private sealed class Session(PluginRuntime runtime)
    {
        public readonly PluginRuntime Runtime = runtime;
        public string? Version;
        public bool Initialized;
        public long LastUse = Environment.TickCount64;
    }

    internal PluginHttpHost(int port, byte[] key, Func<CancellationToken, PluginRuntime> create, TimeSpan timeout)
    {
        if (port is < 1025 or > 65535 || key.Length < 32)
            throw new ArgumentException("Invalid local MCP port or credential.");
        _authority = $"127.0.0.1:{port}";
        _authorization = Encoding.ASCII.GetBytes("Bearer " + PluginCredential.Derive(key, _nonce));
        _proof = PluginCredential.Proof(key, port, _nonce);
        _create = create;
        _timeout = timeout;
        _listener.Prefixes.Add($"http://{_authority}/mcp/");
    }

    internal async Task RunAsync(CancellationToken cancellation)
    {
        using var registration = cancellation.Register(() => _stop.Cancel());
        using var close = _stop.Token.Register(_listener.Close);
        _listener.Start();
        using var timer = new Timer(_ => ExpireIdle(), null, TimeSpan.FromMinutes(1), TimeSpan.FromMinutes(1));
        try
        {
            while (!_stop.IsCancellationRequested)
            {
                var context = await _listener.GetContextAsync();
                if (!_slots.Wait(0))
                {
                    context.Response.StatusCode = 429;
                    context.Response.Close();
                    continue;
                }
                _ = HandleAsync(context);
            }
        }
        catch (Exception) when (_stop.IsCancellationRequested) { }
        finally { Dispose(); }
    }

    private void ExpireIdle()
    {
        foreach (var pair in _sessions)
        {
            var session = pair.Value;
            if (session.Runtime.Stopped || (!session.Runtime.Busy
                && Environment.TickCount64 - Interlocked.Read(ref session.LastUse) > 30 * 60_000))
                Remove(pair.Key);
        }
    }

    private void Remove(string id)
    {
        if (_sessions.TryRemove(id, out var session))
            session.Runtime.Dispose();
    }

    private async Task HandleAsync(HttpListenerContext context)
    {
        var request = context.Request;
        var response = context.Response;
        try
        {
            response.Headers["Cache-Control"] = "no-store";
            if (!IPAddress.IsLoopback(request.RemoteEndPoint.Address)
                || request.Headers["Host"] != _authority
                || (request.Headers["Origin"] is { } origin && origin != "http://" + _authority))
            { response.StatusCode = 403; return; }
            if (request.RawUrl != "/mcp/") { response.StatusCode = 404; return; }
            if (!CryptographicOperations.FixedTimeEquals(_authorization,
                Encoding.UTF8.GetBytes(request.Headers["Authorization"] ?? "")))
            {
                response.Headers["WWW-Authenticate"] = "Bearer";
                response.Headers["X-ArcGIS-Nonce"] = _nonce;
                response.Headers["X-ArcGIS-Proof"] = _proof;
                response.StatusCode = 401;
                return;
            }
            var sid = request.Headers["Mcp-Session-Id"];
            var version = request.Headers["MCP-Protocol-Version"];
            if (version is not (null or "2025-03-26" or "2025-06-18" or "2025-11-25"))
            { response.StatusCode = 400; return; }
            if (sid != null && !_sessions.ContainsKey(sid)) { response.StatusCode = 404; return; }
            if (request.HttpMethod == "DELETE")
            {
                if (sid == null) { response.StatusCode = 400; return; }
                Remove(sid);
                response.StatusCode = 204;
                return;
            }
            if (request.HttpMethod != "POST")
            {
                response.Headers["Allow"] = "POST, DELETE";
                response.StatusCode = 405;
                return;
            }
            if (!string.Equals(request.ContentType?.Split(';')[0].Trim(), "application/json",
                StringComparison.OrdinalIgnoreCase)) { response.StatusCode = 415; return; }
            if (request.ContentLength64 > MaxBody) { response.StatusCode = 413; return; }
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(_stop.Token);
            deadline.CancelAfter(TimeSpan.FromSeconds(10));
            using var body = new MemoryStream();
            byte[] buffer = new byte[16384];
            int n;
            while ((n = await request.InputStream.ReadAsync(buffer, deadline.Token)) > 0)
            {
                if (n + body.Length > MaxBody) { response.StatusCode = 413; return; }
                body.Write(buffer, 0, n);
            }
            using var parsed = JsonDocument.Parse(body.ToArray());
            var msg = parsed.RootElement;
            if (msg.ValueKind != JsonValueKind.Object || !msg.TryGetProperty("jsonrpc", out var rpc)
                || rpc.ValueKind != JsonValueKind.String || !rpc.ValueEquals("2.0")
                || !msg.TryGetProperty("method", out var methodValue)
                || methodValue.ValueKind != JsonValueKind.String
                || (msg.TryGetProperty("params", out var parameters) && parameters.ValueKind != JsonValueKind.Object))
            { response.StatusCode = 400; return; }
            var method = methodValue.GetString()!;
            var notification = method.StartsWith("notifications/", StringComparison.Ordinal);
            var hasId = msg.TryGetProperty("id", out var id);
            if (hasId == notification || (hasId && id.ValueKind == JsonValueKind.String && id.GetString()!.Length > 256)
                || (hasId && id.ValueKind != JsonValueKind.String
                && (id.ValueKind != JsonValueKind.Number || !id.TryGetInt64(out _))))
            { response.StatusCode = 400; return; }
            deadline.CancelAfter(_timeout);
            Session session;
            if (method == "initialize")
            {
                if (sid != null || parameters.ValueKind != JsonValueKind.Object
                    || !parameters.TryGetProperty("protocolVersion", out var offered)
                    || offered.ValueKind != JsonValueKind.String)
                { response.StatusCode = 400; return; }
                sid = Convert.ToHexString(RandomNumberGenerator.GetBytes(24));
                lock (_sessionLock)
                {
                    if (_sessions.Count >= 8) { response.StatusCode = 429; return; }
                    _stop.Token.ThrowIfCancellationRequested();
                    session = new Session(_create(_stop.Token));
                    _sessions[sid] = session;
                }
            }
            else
            {
                if (sid == null) { response.StatusCode = 400; return; }
                if (!_sessions.TryGetValue(sid, out var found) || found.Runtime.Stopped)
                { response.StatusCode = 404; return; }
                session = found;
                if (version != null && session.Version != version) { response.StatusCode = 400; return; }
                if (method == "notifications/initialized") session.Initialized = true;
                else if (!session.Initialized && method != "ping") { response.StatusCode = 400; return; }
            }
            Interlocked.Exchange(ref session.LastUse, Environment.TickCount64);
            JsonElement? reply;
            try
            {
                reply = await session.Runtime.RequestAsync(msg, deadline.Token);
                if (method == "initialize")
                {
                    var agreed = reply!.Value.GetProperty("result").GetProperty("protocolVersion").GetString();
                    if (agreed is not ("2025-03-26" or "2025-06-18" or "2025-11-25"))
                        throw new InvalidDataException("MCP transport version mismatch.");
                    session.Version = agreed;
                    response.Headers["Mcp-Session-Id"] = sid;
                }
            }
            catch
            {
                if (method == "initialize" || session.Runtime.Stopped) Remove(sid);
                throw;
            }
            Interlocked.Exchange(ref session.LastUse, Environment.TickCount64);
            if (reply is null) { response.StatusCode = 202; return; }
            byte[] payload = Encoding.UTF8.GetBytes(reply.Value.GetRawText());
            response.ContentType = "application/json";
            response.ContentLength64 = payload.Length;
            await response.OutputStream.WriteAsync(payload, deadline.Token);
        }
        catch (Exception ex)
        {
            try
            {
                response.StatusCode = ex switch
                {
                    JsonException or ArgumentException => 400,
                    TimeoutException or OperationCanceledException => 504,
                    _ => 503,
                };
            }
            catch { /* Client disconnected. */ }
        }
        finally
        {
            try { response.Close(); } catch { }
            _slots.Release();
        }
    }

    public void Dispose()
    {
        _stop.Cancel();
        _listener.Close();
        foreach (var sid in _sessions.Keys) Remove(sid);
    }
}
