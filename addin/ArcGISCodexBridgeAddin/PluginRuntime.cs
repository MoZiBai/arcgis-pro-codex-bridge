using System.Collections.Concurrent;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;

namespace ArcGISCodexBridgeAddin;

/// One policy engine per MCP session. No command line or path is supplied by a client.
internal sealed class PluginRuntime : IDisposable
{
    private readonly Process _child;
    private readonly CancellationTokenSource _lifetime = new();
    private readonly CancellationTokenRegistration _stopRegistration;
    private readonly SemaphoreSlim _writes = new(1, 1);
    private readonly ConcurrentDictionary<string, TaskCompletionSource<JsonElement>> _pending = new();
    private readonly HashSet<string> _recent = new(StringComparer.Ordinal);
    private readonly Queue<string> _order = new();
    private readonly ConcurrentDictionary<string, CancellationTokenSource> _active = new();
    private readonly TaskCompletionSource _ready = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly Func<string, string, CancellationToken, Task<string>> _dispatch;
    private int _disposed;

    internal PluginRuntime(string python, string root, string version,
        Func<string, string, CancellationToken, Task<string>> dispatch, CancellationToken stop)
    {
        _dispatch = dispatch;
        var info = new ProcessStartInfo
        {
            FileName = python, UseShellExecute = false, CreateNoWindow = true,
            WorkingDirectory = root, RedirectStandardInput = true, RedirectStandardOutput = true,
            RedirectStandardError = true, StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
        };
        info.ArgumentList.Add("-E");
        info.ArgumentList.Add("-s");
        info.ArgumentList.Add(Path.Combine(root, "runtime", "server.py"));
        info.ArgumentList.Add("--config");
        info.ArgumentList.Add(Path.Combine(root, "config", "config.json"));
        info.ArgumentList.Add("--addin-host");
        _child = Process.Start(info) ?? throw new InvalidOperationException("Could not start MCP policy worker.");
        _stopRegistration = stop.Register(_lifetime.Cancel);
        _ = _child.StandardError.BaseStream.CopyToAsync(Stream.Null, _lifetime.Token);
        _ = ReadAsync(version);
    }

    internal bool Stopped => _lifetime.IsCancellationRequested;
    internal bool Busy => !_pending.IsEmpty || !_active.IsEmpty;

    private static string ClientKey(JsonElement id) => id.ValueKind == JsonValueKind.String
        ? "s:" + id.GetString() : "n:" + id.GetInt64().ToString(System.Globalization.CultureInfo.InvariantCulture);

    private async Task WriteAsync(object frame)
    {
        var token = _lifetime.Token;
        var text = JsonSerializer.Serialize(frame);
        await _writes.WaitAsync(token);
        try
        {
            await _child.StandardInput.WriteLineAsync(text.AsMemory(), token);
            await _child.StandardInput.FlushAsync(token);
        }
        finally { _writes.Release(); }
    }

    private async Task ReadAsync(string version)
    {
        try
        {
            while (await _child.StandardOutput.ReadLineAsync(_lifetime.Token) is { } line)
            {
                using var parsed = JsonDocument.Parse(line);
                var msg = parsed.RootElement;
                if (msg.TryGetProperty("kind", out var kind))
                {
                    switch (kind.GetString())
                    {
                        case "ready":
                            if (msg.GetProperty("version").GetString() != version)
                                throw new InvalidDataException("MCP runtime/Add-in version mismatch.");
                            _ready.TrySetResult();
                            break;
                        case "sdk":
                            var id = msg.GetProperty("id").GetString()!;
                            var source = CancellationTokenSource.CreateLinkedTokenSource(_lifetime.Token);
                            if (!_active.TryAdd(id, source)) throw new InvalidDataException("Duplicate SDK frame.");
                            _ = InvokeAsync(id, msg.GetProperty("envelope").GetString()!, source);
                            break;
                        case "cancel":
                            if (_active.TryGetValue(msg.GetProperty("id").GetString()!, out var job))
                            {
                                try { job.Cancel(); } catch (ObjectDisposedException) { }
                            }
                            break;
                        default: throw new InvalidDataException("Unexpected frame from policy worker.");
                    }
                }
                else if (msg.TryGetProperty("id", out var responseId)
                    && _pending.TryGetValue(ClientKey(responseId), out var promise))
                    promise.TrySetResult(msg.Clone());
                // This endpoint uses JSON responses, not SSE. Progress remains
                // available through arcgis_job_status and arcgis_job_history.
            }
        }
        catch (Exception) { /* Fail the in-flight requests below, without replay. */ }
        finally
        {
            _lifetime.Cancel();
            var error = new IOException("MCP policy worker stopped.");
            _ready.TrySetException(error);
            foreach (var pending in _pending.Values) pending.TrySetException(error);
        }
    }

    private async Task InvokeAsync(string id, string envelope, CancellationTokenSource source)
    {
        try
        {
            var response = await _dispatch(id, envelope, source.Token);
            await WriteAsync(new { kind = "reply", id, envelope = response });
        }
        catch (Exception) { _lifetime.Cancel(); }
        finally
        {
            _active.TryRemove(id, out _);
            source.Dispose();
        }
    }

    internal async Task<JsonElement?> RequestAsync(JsonElement message, CancellationToken token)
    {
        await _ready.Task.WaitAsync(TimeSpan.FromSeconds(15), token);
        if (!message.TryGetProperty("id", out var requestId))
        {
            await WriteAsync(new { kind = "request", message });
            return null;
        }
        var key = ClientKey(requestId);
        var promise = new TaskCompletionSource<JsonElement>(TaskCreationOptions.RunContinuationsAsynchronously);
        lock (_recent)
        {
            if (_recent.Contains(key) || !_pending.TryAdd(key, promise))
                throw new ArgumentException("Duplicate MCP request ID; request was not replayed.");
            _recent.Add(key);
            _order.Enqueue(key);
            if (_order.Count > 4096) _recent.Remove(_order.Dequeue());
        }
        try
        {
            await WriteAsync(new { kind = "request", message });
            using var linked = CancellationTokenSource.CreateLinkedTokenSource(token, _lifetime.Token);
            return await promise.Task.WaitAsync(linked.Token);
        }
        catch (OperationCanceledException) when (!_lifetime.IsCancellationRequested)
        {
            await WriteAsync(new { kind = "request", message = new {
                jsonrpc = "2.0", method = "notifications/cancelled", @params = new { requestId }
            } });
            throw;
        }
        finally { _pending.TryRemove(key, out _); }
    }

    public void Dispose()
    {
        if (Interlocked.Exchange(ref _disposed, 1) != 0) return;
        _stopRegistration.Dispose();
        _lifetime.Cancel();
        try
        {
            _child.StandardInput.Close();
            if (!_child.WaitForExit(1500)) _child.Kill(entireProcessTree: true);
        }
        catch (Exception) { /* Shutdown races with natural process exit. */ }
        finally { _child.Dispose(); }
    }
}
