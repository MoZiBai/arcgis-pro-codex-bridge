// No ArcGIS installation required. Only the SDK callback is simulated.
using System.Text.Json;
using ArcGISCodexBridgeAddin;

await ActivityChecks.RunAsync();
if (args is ["--activity-only"])
{
    Console.WriteLine("Activity checks passed.");
    return;
}
var root = args[0];
var key = Convert.FromBase64String(File.ReadAllText(Path.Combine(root, "config", "live-bridge.key")));
var version = args[1];
var stop = new CancellationTokenSource();
var jobs = Directory.CreateDirectory(Path.Combine(root, "queue", "jobs")).FullName;
using (var wake = new QueueWake(jobs))
{
    var file = Path.Combine(jobs, "fixture.json");
    File.WriteAllText(file + ".tmp", "{}");
    File.Move(file + ".tmp", file);
    if (!await wake.WaitAsync(stop.Token, 3000)) throw new Exception("Queue rename did not wake the Add-in.");
    File.Delete(file);
}
var projects = 0;
string? project = null;
var queue = Path.Combine(root, "queue");
PluginBridge? bridge = null;
var activity = new SdkActivity();
bridge = new PluginBridge(queue, key, false, () => project, Dispatch);

Task<object> Dispatch(string action, JsonElement payload, CancellationToken token) =>
    activity.DispatchAsync(action, payload, token, Simulate);

async Task<object> Simulate(string action, JsonElement payload, CancellationToken token, ActivityStep? step)
{
    if (action == "execute_batch")
        return await OrderedBatch.RunAsync(payload, token, Simulate, SignedEnvelope.SafeErrorMessage, () => project,
            (map, name, uri) => uri == "layer-1" ? Task.CompletedTask : throw new InvalidDataException(), activity);
    if (action == "describe_layer" && payload.TryGetProperty("layer_name", out var name))
    {
        if (name.ValueEquals("slow")) await Task.Delay(30000, token);
        return new { path = Path.Combine(root, "data", "demo.tif"), map = "示例" };
    }
    if (action == "status") return new { available = project != null, project,
        protocol_version = version, addin_version = version, http_host = bridge!.HttpState };
    if (action == "capabilities") return new { protocol_version = version, actions = new[] { "status" } };
    if (action == "add_data") return new { map = "示例", added = new[] { "新图层" }, layer_uris = new[] { "layer-1" } };
    if (action == "run_geoprocessing" && payload.GetProperty("tool").ValueEquals("analysis.Buffer")
        && payload.GetProperty("args")[2].ValueEquals("failure"))
        throw new InvalidOperationException("test GP failed");
    if (action == "create_map")
    {
        if (payload.GetProperty("map_name").ValueEquals("change-project"))
            project = Path.Combine(root, "out", "different.aprx");
        return new { count = Interlocked.Increment(ref projects) };
    }
    return payload;
}

var task = bridge.RunHttpAsync(root, version, stop.Token);
if (bridge.HttpState != "enabled")
{
    // Configuration loads asynchronously. Do not signal readiness prematurely.
    for (int i = 0; i < 200 && !task.IsCompleted && bridge.HttpState != "enabled"; i++)
        await Task.Delay(10);
}
if (bridge.HttpState != "enabled") throw new Exception("HTTP host failed: " + bridge.HttpState);
var collision = new PluginBridge(queue, key, false, () => project, Dispatch);
using var bound = new CancellationTokenSource(TimeSpan.FromSeconds(2));
await collision.RunHttpAsync(root, version, bound.Token);
if (!collision.HttpState.StartsWith("unavailable:")) throw new Exception("Duplicate HTTP listener accepted.");
var worker = bridge.RunQueueLoopAsync(stop.Token);
if (worker.IsCompleted) await worker;
Console.WriteLine("ready");
await Console.In.ReadLineAsync();
stop.Cancel();
await Task.WhenAll(task, worker);
