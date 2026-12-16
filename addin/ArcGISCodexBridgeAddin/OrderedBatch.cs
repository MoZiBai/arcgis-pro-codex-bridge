using System.Diagnostics;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace ArcGISCodexBridgeAddin;

// Only names from add_data can be bound, never arbitrary paths, GP commands
// or permission flags. Keep the action plan under runtime policy control.
internal static class OrderedBatch
{
    internal static async Task<object> RunAsync(
        JsonElement payload, CancellationToken token,
        Func<string, JsonElement, CancellationToken, ActivityStep?, Task<object>> dispatch,
        Func<Exception, string> safeError, Func<string?> currentProject,
        Func<string, string, string, Task> checkBinding, SdkActivity activity)
    {
        var commands = payload.GetProperty("commands");
        if (commands.ValueKind != JsonValueKind.Array || commands.GetArrayLength() is < 1 or > 100)
            throw new ArgumentException("A batch requires 1–100 commands.");
        bool keepGoing = payload.TryGetProperty("continue_on_error", out var keep) && keep.GetBoolean();
        bool compact = payload.TryGetProperty("compact", out var brief) && brief.GetBoolean();
        var results = new List<object>();
        var succeeded = new HashSet<int>();
        var layers = new Dictionary<int, (string Map, string Name, string Uri)>();
        var project = currentProject();
        var total = commands.GetArrayLength();
        // Do not open the pane for health checks or a status-only benchmark.
        var visible = commands.EnumerateArray().Any(c => c.ValueKind == JsonValueKind.Object &&
            c.TryGetProperty("action", out var a) && a.ValueKind == JsonValueKind.String &&
            !SdkActivity.IsProbe(a.GetString()!));
        foreach (var command in commands.EnumerateArray())
        {
            token.ThrowIfCancellationRequested();
            if (!string.Equals(project, currentProject(), StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Project changed during the batch; remaining steps were stopped.");
            int index = results.Count + 1;
            var action = command.GetProperty("action").GetString();
            if (string.IsNullOrWhiteSpace(action) || action is "execute_batch" or "run_arcpy_worker")
                throw new ArgumentException("Invalid batch action.");
            var timer = Stopwatch.StartNew();
            ActivityStep? step = null;
            try
            {
                if (command.TryGetProperty("depends_on", out var depends)
                    && depends.EnumerateArray().Any(dep => !succeeded.Contains(dep.GetInt32())))
                {
                    if (visible) activity.Begin(action, default, index, total)?.Skipped();
                    results.Add(new { index, action, ok = false, skipped = true, error = "Dependency did not succeed." });
                    if (!keepGoing) break;
                    continue;
                }
                var args = command.GetProperty("payload");
                if (command.TryGetProperty("layer_from_step", out var source))
                {
                    if (!layers.TryGetValue(source.GetInt32(), out var layer)
                        || action is not ("manage_layers" or "apply_symbology" or "apply_vector_symbology"
                            or "apply_raster_symbology" or "zoom_to_layer" or "reorder_layer" or "configure_labels"))
                        throw new ArgumentException("Cannot bind the added layer to this step.");
                    await checkBinding(layer.Map, layer.Name, layer.Uri);
                    var bound = JsonNode.Parse(args.GetRawText())!.AsObject();
                    bound["map_name"] = layer.Map;
                    if (action == "manage_layers")
                    {
                        bound["all"] = false;
                        bound["layer_names"] = new JsonArray(JsonValue.Create(layer.Name));
                    }
                    else bound["layer_name"] = layer.Name;
                    args = JsonSerializer.SerializeToElement(bound);
                }
                if (visible) step = activity.Begin(action, args, index, total);
                var result = await dispatch(action, args, token, step);
                if (action is "create_blank_project" or "save_project_as" or "save_copy")
                    project = currentProject();
                if (action == "add_data")
                {
                    var added = JsonSerializer.SerializeToElement(result);
                    var names = added.GetProperty("added");
                    if (names.GetArrayLength() == 1)
                        layers[index] = (added.GetProperty("map").GetString()!, names[0].GetString()!,
                            added.GetProperty("layer_uris")[0].GetString()!);
                }
                else if (action == "manage_layers" && source.ValueKind == JsonValueKind.Number
                    && args.TryGetProperty("name", out var name) && name.ValueKind == JsonValueKind.String
                    && !string.IsNullOrWhiteSpace(name.GetString()))
                {
                    var original = layers[source.GetInt32()];
                    layers[source.GetInt32()] = (original.Map, name.GetString()!, original.Uri);
                }
                succeeded.Add(index);
                step?.Completed(action, result);
                results.Add(new
                {
                    index, action, ok = true, elapsed_ms = timer.ElapsedMilliseconds,
                    result = compact && index < commands.GetArrayLength() ? null : result,
                });
            }
            catch (Exception exception)
            {
                if (visible) (step ?? activity.Begin(action, default, index, total))?.Failed(exception);
                if (exception is OperationCanceledException) throw;
                results.Add(new
                {
                    index, action, ok = false, elapsed_ms = timer.ElapsedMilliseconds,
                    error = safeError(exception), type = exception.GetType().Name,
                });
                if (!keepGoing) break;
            }
        }
        return new { results, ok = succeeded.Count == commands.GetArrayLength(),
            total = commands.GetArrayLength(), succeeded = succeeded.Count };
    }
}
