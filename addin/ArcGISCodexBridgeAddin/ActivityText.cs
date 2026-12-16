using System.Globalization;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace ArcGISCodexBridgeAddin;

internal static class ActivityText
{
    // UI labels follow Pro's culture, even for callbacks from a worker thread.
    private static bool _zh = CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "zh";
    internal static void UseCulture(CultureInfo culture) => _zh = culture.TwoLetterISOLanguageName == "zh";
    internal static string T(string zh, string en) => _zh ? zh : en;
    internal static string Dependency => T("前置步骤未成功", "Dependency did not succeed");
    internal static string Statistics(ActivityTotals totals)
    {
        if (totals.Actions == 0) return T("本次会话 · 保留最近 100 条记录", "This session · Last 100 entries");
        var elapsed = totals.Execution;
        var time = elapsed.TotalSeconds < 1 ? "<1 s" : $"{(int)elapsed.TotalMinutes:00}:{elapsed.Seconds:00}";
        return T($"累计 {totals.Actions} 次  ·  失败 {totals.Failed}  ·  执行 {time}",
            $"{totals.Actions} actions  ·  {totals.Failed} failed  ·  {time} active");
    }

    internal static string Command(ActivityItem item) => item.Action switch
    {
        "run_geoprocessing" => "GP › " + (item.Target.Length > 0 ? item.Target : item.Action),
        "run_arcpy_worker" => "ArcPy › " + item.Action,
        _ => "SDK › " + item.Action
    };
    internal static string Summary(BatchTotals? batch, bool running)
    {
        if (batch is null) return "";
        var parts = new List<string>();
        void Count(int count, string zh, string en)
        {
            if (count > 0) parts.Add(T($"{zh} {count}", $"{count} {en}"));
        }
        Count(batch.Done, "完成", "done");
        Count(batch.Failed, "失败", "failed");
        Count(batch.Review, "复核", "for review");
        Count(batch.Skipped, "跳过", "skipped");
        Count(batch.Cancelled, "取消", "cancelled");
        if (!running) Count(batch.Remaining, "未执行", "not run");
        return string.Join("  ·  ", parts);
    }
    internal static string CheckCounts(int? errors, int? warnings) =>
        T($"{errors ?? 0} 个错误 · {warnings ?? 0} 个警告", $"{errors ?? 0} errors · {warnings ?? 0} warnings");

    private static readonly Regex Sensitive = new(
        @"(?:[a-z]:[\\/]|[\\/]{2}|(?:^|[\s""'=:(])[/~]|@|://|password|passwd|secret|bearer|credential|cookie|token|api[_-]?key|signature|authorization|\b(?:pwd|uid|user\s*id)\s*=|[a-z0-9_=-]{32,})",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.NonBacktracking);

    internal static string Clean(string? value, int limit = 72)
    {
        if (string.IsNullOrWhiteSpace(value) || value.Length > 1024 || Sensitive.IsMatch(value)) return "";
        var clean = new string(value.Select(c => char.IsControl(c) ||
            CharUnicodeInfo.GetUnicodeCategory(c) == UnicodeCategory.Format ? ' ' : c).ToArray()).Trim();
        return clean.Length <= limit ? clean : clean[..(limit - 1)] + "…";
    }

    internal static string ActionId(string action) => action.Length is > 0 and <= 80 &&
        action.All(c => c is >= 'a' and <= 'z' or '_' or >= '0' and <= '9') ? action : "sdk";

    internal static string Target(string action, JsonElement data)
    {
        if (data.ValueKind != JsonValueKind.Object) return "";
        string Label(string key) => data.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.String
            ? Clean(v.GetString()) : "";
        if (action == "run_geoprocessing") return Label("tool");
        if (action == "add_map_surround")
        {
            var kind = Label("surround_type").ToLowerInvariant() switch
            {
                "legend" => T("图例", "Legend"),
                "north_arrow" or "northarrow" => T("指北针", "North arrow"),
                "scale_bar" or "scalebar" => T("比例尺", "Scale bar"),
                _ => ""
            };
            if (kind.Length > 0) return Label("map_frame_name") is { Length: > 0 } frame ? $"{kind} · {frame}" : kind;
        }
        if (action is "create_blank_project" or "save_project_as" or "save_copy") return Label("map_name");
        if (action == "add_data" && data.TryGetProperty("data_paths", out var files)
            && files.ValueKind == JsonValueKind.Array && files.GetArrayLength() > 0)
        {
            if (files.GetArrayLength() > 1)
                return T($"{files.GetArrayLength()} 个数据集", $"{files.GetArrayLength()} datasets");
            if (files[0].ValueKind == JsonValueKind.String)
            {
                var file = files[0].GetString()!;
                if (file.Length <= 2048 && !file.Contains("://") && file.IndexOfAny(['?', '#', '@']) == -1)
                    return Clean(file[(file.LastIndexOfAny(['/', '\\']) + 1)..]);
            }
        }
        if (action == "manage_layers" && Label("name") is { Length: > 0 } renamed) return renamed;
        foreach (var key in new[] { "element_name", "layer_name", "map_frame_name", "layout_name", "map_name" })
            if (Label(key) is { Length: > 0 } label) return label;
        return "";
    }

    internal static string Error(Exception error)
    {
        var text = Clean(error.Message, 180);
        if (text.Length > 0) return text;
        var code = Regex.Match(error.Message, @"(?:ERROR |^GP [a-zA-Z0-9_.]+ failed \()([0-9]{1,10})\b",
            RegexOptions.CultureInvariant | RegexOptions.NonBacktracking);
        if (code.Success) return T($"错误 {code.Groups[1].Value}，请在客户端查看详情。",
            $"Error {code.Groups[1].Value}. Check the client for details.");
        return error switch
        {
            UnauthorizedAccessException => T("无访问权限，请检查数据目录。", "Access denied. Check data permissions."),
            System.IO.FileNotFoundException => T("找不到文件，请检查数据源。", "File not found. Check the data source."),
            TimeoutException => T("操作超时，重试前请核对项目。", "Timed out. Check project state before retrying."),
            _ => T("请在客户端查看错误详情。", "Check the client for error details.")
        };
    }

    internal static string State(ActivityState state) => state switch
    {
        ActivityState.Running => T("正在执行", "Running"),
        ActivityState.Done => T("已完成", "Done"),
        ActivityState.Review => T("需复核", "Review"),
        ActivityState.Failed => T("失败", "Failed"),
        ActivityState.Skipped => T("已跳过", "Skipped"),
        _ => T("已取消", "Cancelled")
    };

    internal static string Title(string action) => action switch
    {
        "create_blank_project" => T("创建空白项目", "Create project"),
        "save_project_as" or "save_copy" => T("另存项目副本", "Save project copy"),
        "save_project" => T("保存项目", "Save project"),
        "project_inventory" => T("读取项目清单", "Read project inventory"),
        "create_map" => T("创建地图", "Create map"),
        "open_map" => T("打开地图", "Open map"),
        "get_camera" => T("读取地图视角", "Read map camera"),
        "set_camera" => T("调整地图视角", "Adjust map camera"),
        "configure_map_properties" => T("设置地图属性", "Configure map properties"),
        "add_data" => T("加载数据", "Add data"),
        "manage_layers" => T("设置图层", "Configure layers"),
        "reorder_layer" => T("调整图层顺序", "Reorder layer"),
        "describe_layer" => T("读取图层信息", "Inspect layer"),
        "zoom_to_layer" => T("缩放至图层", "Zoom to layer"),
        "apply_raster_symbology" => T("设置栅格色带", "Style raster"),
        "apply_vector_symbology" or "apply_symbology" => T("设置图层符号", "Style layer"),
        "configure_labels" => T("配置标注", "Configure labels"),
        "run_geoprocessing" => T("地理处理", "Geoprocessing"),
        "run_arcpy_worker" => T("运行 ArcPy", "Run ArcPy"),
        "create_layout" => T("创建布局", "Create layout"),
        "open_layout" => T("打开布局", "Open layout"),
        "add_map_frame" => T("添加地图框", "Add map frame"),
        "configure_map_frame" => T("调整地图框", "Adjust map frame"),
        "zoom_layout" => T("调整图框范围", "Zoom map frame"),
        "add_extent_indicator" => T("添加范围指示器", "Add extent indicator"),
        "add_map_surround" => T("添加制图要素", "Add map surround"),
        "configure_map_surround" => T("调整制图要素", "Configure map surround"),
        "add_map_grid" => T("添加格网", "Add grid"),
        "add_layout_ticks" => T("添加图框刻度", "Add frame ticks"),
        "add_layout_colorbar" or "add_raster_colorbar_from_layer" => T("添加色标", "Add color bar"),
        "add_layout_graphics" => T("添加布局图形", "Add graphics"),
        "set_layout_text" => T("设置布局文字", "Set layout text"),
        "arrange_layout_elements" => T("排列布局元素", "Arrange layout elements"),
        "update_layout_element" => T("调整布局元素", "Adjust layout element"),
        "validate_layout" => T("检查布局", "Check layout"),
        "export_layout" => T("导出布局", "Export layout"),
        "execute_batch" => T("批处理", "Batch"),
        _ => CultureInfo.InvariantCulture.TextInfo.ToTitleCase(action.Replace('_', ' '))
    };
}
