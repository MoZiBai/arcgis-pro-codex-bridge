using System.Diagnostics;
using System.IO;
using System.Text.Json;

namespace ArcGISCodexBridgeAddin;

/// The pipe and the legacy queue have exactly one SDK entry point per Pro process.
/// The caller provides the only two operations that need Esri assemblies.
internal sealed class PluginBridge(
    string queueRoot, byte[] signingKey, bool debug,
    Func<string?> currentProject, Func<string, JsonElement, CancellationToken, Task<object>> dispatch)
{
    private readonly string _session = Guid.NewGuid().ToString("N");
    private readonly SemaphoreSlim _gate = new(1, 1);
    private volatile string _httpState = "disabled";
    internal string HttpState => _httpState;

    internal async Task RunHttpAsync(string root, string version, CancellationToken stop)
    {
        try
        {
            using var config = JsonDocument.Parse(await File.ReadAllTextAsync(
                Path.Combine(root, "config", "config.json"), stop));
            var settings = config.RootElement;
            if (!settings.TryGetProperty("mcp_transport", out var mode) || !mode.ValueEquals("addin_http"))
                return;
            var python = settings.GetProperty("mcp_python").GetString()!;
            if (!Path.IsPathFullyQualified(python) || !File.Exists(python)
                || !File.Exists(Path.Combine(root, "runtime", "server.py")))
                throw new InvalidOperationException("Installed MCP runtime missing.");
            var port = settings.GetProperty("mcp_http_port").GetInt32();
            int Timeout(string name, int fallback) => settings.TryGetProperty(name, out var n)
                && n.TryGetInt32(out var seconds) ? seconds : fallback;
            int seconds = Math.Clamp(Math.Max(Timeout("timeout_seconds", 1800),
                Timeout("live_bridge_timeout_seconds", 180)), 1, 86_400);
            using var host = new PluginHttpHost(port, signingKey,
                ct => new PluginRuntime(python, root, version, InvokePipeAsync, ct),
                TimeSpan.FromSeconds(seconds + 30));
            var running = host.RunAsync(stop);
            if (!running.IsCompleted) _httpState = "enabled";
            await running;
            _httpState = "disabled";
        }
        catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
        catch (Exception ex)
        {
            // Never block Pro startup or disable the signed queue on a port/config error.
            _httpState = "unavailable:" + ex.GetType().Name;
        }
    }

    private static string Identifier(JsonElement job, string name)
    {
        var value = job.GetProperty(name).GetString();
        return Guid.TryParseExact(value, "N", out _) && value!.Length == 32
            ? value : throw new InvalidDataException("Invalid bridge request identity.");
    }

    private static void CheckId(JsonElement job, string id)
    {
        if (Identifier(job, "id") != id)
            throw new InvalidDataException("Mismatched bridge request identity.");
    }

    private void ValidateJobEnvelope(JsonElement job, string action)
    {
        if (!job.TryGetProperty("expires_at", out var expires)
            || expires.ValueKind != JsonValueKind.Number
            || !expires.TryGetDouble(out var expiresAt) || !double.IsFinite(expiresAt)
            || DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0 >= expiresAt)
            throw new TimeoutException("Request expired before ArcGIS Pro claimed it.");
        if (action is "status" or "capabilities") return;
        if (!job.TryGetProperty("expected_session_id", out var session)
            || session.ValueKind != JsonValueKind.String || !session.ValueEquals(_session))
            throw new InvalidOperationException("ArcGIS Pro restarted; refusing delayed execution.");
        if (!job.TryGetProperty("expected_project_path", out var project)
            || project.ValueKind is not (JsonValueKind.String or JsonValueKind.Null)
            || !SameProject(project.GetString(), currentProject()))
            throw new InvalidOperationException("The open ArcGIS Pro project changed; refusing execution.");
    }

    private static bool SameProject(string? left, string? right)
    {
        if (string.IsNullOrWhiteSpace(left) || string.IsNullOrWhiteSpace(right))
            return string.IsNullOrWhiteSpace(left) && string.IsNullOrWhiteSpace(right);
        return string.Equals(Path.TrimEndingDirectorySeparator(Path.GetFullPath(left)),
            Path.TrimEndingDirectorySeparator(Path.GetFullPath(right)), StringComparison.OrdinalIgnoreCase);
    }

    private string Failure(string id, Exception error, double elapsed = 0)
    {
        var payload = new Dictionary<string, object?>
        {
            ["id"] = id, ["ok"] = false, ["error"] = SignedEnvelope.SafeErrorMessage(error),
            ["type"] = error.GetType().Name, ["bridge_session_id"] = _session,
            ["project_path"] = currentProject(), ["sdk_elapsed_ms"] = elapsed,
        };
        if (debug) payload["detail"] = error.ToString();
        return SignedEnvelope.Create(payload, signingKey);
    }

    private async Task<string> InvokePipeAsync(string id, string envelope, CancellationToken token)
    {
        try
        {
            using var doc = SignedEnvelope.Open(envelope, signingKey);
            CheckId(doc.RootElement, id);
            return await ExecuteAsync(id, doc.RootElement, token);
        }
        catch (Exception ex) { return Failure(id, ex); }
    }

    private async Task<string> ExecuteAsync(string id, JsonElement job, CancellationToken token)
    {
        await _gate.WaitAsync(token);
        var timer = new Stopwatch();
        try
        {
            token.ThrowIfCancellationRequested();
            var action = job.GetProperty("action").GetString() ?? throw new InvalidDataException();
            // Check after acquiring the gate: a project can change while a request waits.
            ValidateJobEnvelope(job, action);
            timer.Start();
            var result = await dispatch(action, job.GetProperty("payload"), token);
            timer.Stop();
            return SignedEnvelope.Create(new
            {
                id, ok = true, result, bridge_session_id = _session, project_path = currentProject(),
                sdk_elapsed_ms = timer.Elapsed.TotalMilliseconds,
            }, signingKey);
        }
        catch (Exception ex) { return Failure(id, ex, timer.Elapsed.TotalMilliseconds); }
        finally { _gate.Release(); }
    }

    internal async Task RunQueueLoopAsync(CancellationToken stop)
    {
        string Folder(string name) => Directory.CreateDirectory(Path.Combine(queueRoot, name)).FullName;
        var jobs = Folder("jobs");
        var processing = Folder("processing");
        var results = Folder("results");
        var cancellations = Folder("cancellations");
        var completed = Folder("completed");
        var nextCleanup = DateTime.MinValue;
        using var wake = new QueueWake(jobs);
        while (!stop.IsCancellationRequested)
        {
            try
            {
                // The queue has one consumer. Never re-run an interrupted operation.
                foreach (var file in Directory.EnumerateFiles(processing, "*.json"))
                {
                    stop.ThrowIfCancellationRequested();
                    var id = Path.GetFileNameWithoutExtension(file);
                    if (!Guid.TryParseExact(id, "N", out _)) continue;
                    var resultPath = Path.Combine(results, id + ".json");
                    if (!File.Exists(resultPath))
                    {
                        var failure = SignedEnvelope.Create(new
                        {
                            id, ok = false, type = "InterruptedBridgeJob", bridge_session_id = _session,
                            error = "The previous operation was interrupted. Check project state before retrying.",
                            project_path = currentProject(),
                        }, signingKey);
                        await WriteAtomicAsync(resultPath, failure, stop);
                    }
                    File.Delete(file);
                }
                if (DateTime.UtcNow >= nextCleanup)
                {
                    Cleanup(cancellations, TimeSpan.FromHours(1));
                    Cleanup(completed, TimeSpan.FromHours(24));
                    Cleanup(results, TimeSpan.FromHours(24));
                    nextCleanup = DateTime.UtcNow.AddHours(1);
                }
                foreach (var file in Directory.EnumerateFiles(jobs, "*.json").OrderBy(File.GetCreationTimeUtc))
                {
                    stop.ThrowIfCancellationRequested();
                    var id = Path.GetFileNameWithoutExtension(file);
                    if (!Guid.TryParseExact(id, "N", out _)) continue;
                    var claimed = Path.Combine(processing, Path.GetFileName(file));
                    try { File.Move(file, claimed); }
                    catch (IOException) { continue; }
                    var response = await ProcessJobAsync(id, claimed, completed, cancellations, stop);
                    await WriteAtomicAsync(Path.Combine(results, id + ".json"), response, stop);
                    File.Delete(claimed);
                }
            }
            catch (OperationCanceledException) when (stop.IsCancellationRequested) { break; }
            catch (Exception) { /* Retry transient IO failures without executing a claimed job twice. */ }
            try { await wake.WaitAsync(stop); }
            catch (OperationCanceledException) when (stop.IsCancellationRequested) { break; }
        }
    }

    private async Task<string> ProcessJobAsync(string id, string claimed, string completed,
        string cancellations, CancellationToken stop)
    {
        try
        {
            using var doc = SignedEnvelope.Open(await File.ReadAllTextAsync(claimed, stop), signingKey);
            var job = doc.RootElement;
            CheckId(job, id);
            var key = Identifier(job, "idempotency_key");
            var cache = Path.Combine(completed, key + ".json");
            if (File.Exists(cache))
            {
                var previous = await File.ReadAllTextAsync(cache, stop);
                using var verified = SignedEnvelope.Open(previous, signingKey);
                CheckId(verified.RootElement, id);
                return previous;
            }
            var marker = Path.Combine(cancellations, id + ".json");
            using var cancel = CancellationTokenSource.CreateLinkedTokenSource(stop);
            if (await IsCancelledAsync(marker, id, stop)) cancel.Cancel();
            var watcher = WatchCancellationAsync(marker, id, cancel);
            string response;
            try { response = await ExecuteAsync(id, job, cancel.Token); }
            finally
            {
                cancel.Cancel();
                try { await watcher; } catch (OperationCanceledException) { }
            }
            await WriteAtomicAsync(cache, response, stop);
            return response;
        }
        catch (Exception ex) when (!stop.IsCancellationRequested) { return Failure(id, ex); }
    }

    private async Task WatchCancellationAsync(string marker, string id, CancellationTokenSource cancel)
    {
        while (!cancel.IsCancellationRequested)
        {
            await Task.Delay(100, cancel.Token);
            if (await IsCancelledAsync(marker, id, cancel.Token)) cancel.Cancel();
        }
    }

    private async Task<bool> IsCancelledAsync(string marker, string id, CancellationToken token)
    {
        if (!File.Exists(marker)) return false;
        try
        {
            using var doc = SignedEnvelope.Open(await File.ReadAllTextAsync(marker, token), signingKey);
            CheckId(doc.RootElement, id);
            return true;
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException
            or InvalidOperationException or KeyNotFoundException or InvalidDataException) { return false; }
    }

    private static async Task WriteAtomicAsync(string path, string text, CancellationToken stop)
    {
        var tmp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        await File.WriteAllTextAsync(tmp, text, stop);
        File.Move(tmp, path, true);
    }

    private static void Cleanup(string directory, TimeSpan retention)
    {
        var cutoff = DateTime.UtcNow - retention;
        foreach (var file in Directory.EnumerateFiles(directory, "*.json"))
        {
            try
            {
                if (Guid.TryParseExact(Path.GetFileNameWithoutExtension(file), "N", out _)
                    && File.GetLastWriteTimeUtc(file) < cutoff) File.Delete(file);
            }
            catch (Exception) { /* Retention is best-effort. */ }
        }
    }
}
