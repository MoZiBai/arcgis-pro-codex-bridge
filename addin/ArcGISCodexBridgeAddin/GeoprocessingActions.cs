using System.Text.Json;
using ArcGIS.Desktop.Core.Geoprocessing;
using ArcGIS.Desktop.Framework.Threading.Tasks;
using ArcGIS.Desktop.Mapping;

namespace ArcGISCodexBridgeAddin;

internal static class GeoprocessingActions
{
    internal static async Task<object> RunAsync(
        JsonElement payload,
        CancellationToken cancellationToken,
        ActivityStep? progress)
    {
        var tool = BridgeSupport.String(payload, "tool")
            ?? throw new ArgumentException("tool is required");
        if (tool.StartsWith("ddd.", StringComparison.OrdinalIgnoreCase))
        {
            tool = "3d." + tool[4..];
        }
        if (payload.TryGetProperty("kwargs", out var kwargs)
            && kwargs.ValueKind == JsonValueKind.Object
            && kwargs.EnumerateObject().Any())
        {
            throw new ArgumentException(
                "Named parameters must be resolved against the installed GP signature by the runtime.");
        }

        var rawArguments = payload.TryGetProperty("args", out var args)
            && args.ValueKind == JsonValueKind.Array
            ? args.EnumerateArray().Select(JsonValue).ToArray()
            : Array.Empty<object?>();
        var parameters = Geoprocessing.MakeValueArray(rawArguments);
        var environments = Geoprocessing.MakeEnvironmentArray(
            overwriteoutput: BridgeSupport.Bool(payload, "overwrite_output", false));
        var flags = GPExecuteToolFlags.None;
        if (BridgeSupport.Bool(payload, "add_outputs_to_map", true))
        {
            var mapName = BridgeSupport.String(payload, "map_name");
            if (!string.IsNullOrWhiteSpace(mapName)
                && !await QueuedTask.Run(() => string.Equals(
                    MapView.Active?.Map?.Name, mapName, StringComparison.OrdinalIgnoreCase)))
            {
                throw new ArgumentException(
                    "GP adds to the active map only. Set add_outputs_to_map=false and use add_data for a different map.");
            }
            flags |= GPExecuteToolFlags.AddOutputsToMap;
        }

        var result = await Geoprocessing.ExecuteToolAsync(
            tool,
            parameters,
            environments,
            cancellationToken,
            (name, value) => progress?.Progress(name, value),
            flags);
        cancellationToken.ThrowIfCancellationRequested();
        if (result is null)
        {
            throw new InvalidOperationException(
                $"ArcGIS Pro returned no geoprocessing result for tool: {tool}");
        }
        if (result.IsFailed)
        {
            var detail = string.Join(" | ", result.Messages?.Where(item => item != null)
                .Select(item => item.Text).TakeLast(3) ?? Array.Empty<string>());
            throw new InvalidOperationException($"GP {tool} failed ({result.ErrorCode}): {detail}");
        }
        var messages = result.Messages?
            .Where(message => message is not null)
            .Select(message => new
            {
                type = message.Type.ToString(),
                text = message.Text,
            }).ToArray();
        return new
        {
            tool,
            failed = result.IsFailed,
            error_code = result.ErrorCode,
            return_value = result.ReturnValue,
            messages,
            added_outputs_to_map = BridgeSupport.Bool(payload, "add_outputs_to_map", true),
        };
    }

    private static object? JsonValue(JsonElement value)
    {
        return value.ValueKind switch
        {
            JsonValueKind.String => value.GetString(),
            JsonValueKind.Number when value.TryGetInt64(out var integer) => integer,
            JsonValueKind.Number => value.GetDouble(),
            JsonValueKind.True => true,
            JsonValueKind.False => false,
            // Named arguments can leave holes at earlier optional positions.
            JsonValueKind.Null => string.Empty,
            JsonValueKind.Array => value.EnumerateArray().Select(JsonValue).ToArray(),
            _ => value.GetRawText(),
        };
    }
}
