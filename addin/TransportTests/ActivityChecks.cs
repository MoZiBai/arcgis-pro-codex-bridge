using System.Text.Json;
using ArcGISCodexBridgeAddin;

internal static class ActivityChecks
{
    private static void Check(bool condition, string reason)
    {
        if (!condition) throw new Exception("Activity contract failed: " + reason);
    }

    internal static async Task RunAsync()
    {
        var events = new SdkActivity();
        var redacted = ActivityText.Error(new Exception(@"GP analysis.Buffer failed (1234): C:\private\road.shp"));
        Check(redacted.Contains("1234") && !redacted.Contains("private") &&
            ActivityText.Clean("UID=test;PWD=private").Length == 0, "error code or sensitive connection");
        var surround = ActivityText.Target("add_map_surround", JsonSerializer.SerializeToElement(
            new { surround_type = "north_arrow", map_frame_name = "Terrain" }));
        Check(surround == ActivityText.T("指北针 · Terrain", "North arrow · Terrain"), "map surround label");
        events.Changed += () => throw new InvalidOperationException("UI unavailable");
        var gp = JsonSerializer.SerializeToElement(new { tool = "3d.HillShade" });
        var first = events.Begin("run_geoprocessing", gp)!;
        first.Progress("OnProgressPos", 63);
        first.Progress("OnProgressMessage", "Calculating hillshade");
        first.Progress("OnProgressPos", -1);
        first.Progress("OnProgressPos", 135);
        first.Progress("OnProgressPos", "70");
        first.Progress("OnProgressMessage", @"C:\private\report.shp");
        first.Progress("OnProgressMessage", "https://example.invalid/?token=secret");
        first.Progress("OnMessage", "unaudited exception");
        Check(events.Snapshot().Current is { ToolPercent: 63, Target: "3d.HillShade",
            Detail: "Calculating hillshade" }, "GP payload / bounds / redaction");
        Check(ActivityText.Command(events.Snapshot().Current!) == "GP › 3d.HillShade" &&
            events.Snapshot().Totals.Actions == 1, "GP command counter");
        first.Completed("run_geoprocessing", new { failed = false });
        var second = events.Begin("add_data", JsonSerializer.SerializeToElement(
            new { data_paths = new[] { @"C:\private\DEM.tif" } }))!;
        first.Progress("OnProgressPos", 95);
        first.Failed(new Exception("late"));
        events.ClearHistory();
        Check(events.Snapshot() is { Current: { Target: "DEM.tif", ToolPercent: null }, History.Length: 0,
            Totals: { Actions: 1, Failed: 0 } },
            "clear or stale event changed current step");
        second.Failed(new Exception(@"No access to C:\private\DEM.tif"));
        Check(!events.Snapshot().History.Single().Detail.Contains("private"), "path in failure");
        var third = events.Begin("save_project", default)!;
        third.Completed("save_project", new { success = false });
        Check(events.Snapshot().History[0].State == ActivityState.Failed, "negative result marked as success");
        events.ClearHistory();
        var executed = 0;
        Task<object> Dispatch(string action, JsonElement data, CancellationToken token, ActivityStep? current)
        {
            if (action == "execute_batch")
                return OrderedBatch.RunAsync(data, token, Dispatch, SignedEnvelope.SafeErrorMessage, () => "project",
                    (_, _, _) => Task.CompletedTask, events);
            if (action == "run_geoprocessing") throw new InvalidOperationException("GP failure");
            if (action == "save_project") throw new OperationCanceledException();
            if (action == "validate_layout") return Task.FromResult<object>(new { valid = false, error_count = 2 });
            if (action == "add_data") executed++;
            return Task.FromResult<object>(new { });
        }
        async Task Batch(string json)
        {
            using var data = JsonDocument.Parse(json);
            await events.DispatchAsync("execute_batch", data.RootElement, CancellationToken.None, Dispatch);
        }
        await events.DispatchAsync("status", default, CancellationToken.None, Dispatch);
        await Batch("""{"commands":[{"action":"status","payload":{}},{"action":"capabilities","payload":{}}]}""");
        Check(events.Snapshot() is { History.Length: 0, Totals.Actions: 0 }, "probe added to history");
        await Batch("""
          {"compact":true,"continue_on_error":true,"commands":[
              {"action":"run_geoprocessing","payload":{"tool":"analysis.Buffer"}},
              {"action":"add_data","depends_on":[1],"payload":{}},
              {"action":"validate_layout","payload":{}},
              {"action":"open_map","payload":{"map_name":"Terrain"}}]}
          """);
        var rows = events.Snapshot().History;
        Check(events.Snapshot().Totals is { Actions: 3, Failed: 1 } &&
            events.Snapshot().Totals.Execution == rows.Where(row => row.State != ActivityState.Skipped)
                .Aggregate(TimeSpan.Zero, (time, row) => time + row.Duration), "skipped action counted");
        Check(ActivityText.Command(rows[0]) == "SDK › open_map", "SDK command label");
        Check(events.Snapshot().Batch is { Done: 1, Failed: 1, Review: 1, Skipped: 1, Remaining: 0 },
            "last successful step hid partial failure");
        Check(executed == 0 && rows.Length == 4 &&
            rows[0] is { Index: 4, Total: 4, State: ActivityState.Done, Target: "Terrain" } &&
            rows[1].State == ActivityState.Review && rows[2].State == ActivityState.Skipped &&
            rows[3].State == ActivityState.Failed, "partial compact batch");
        await Batch("""
            {"commands":[{"action":"run_geoprocessing","payload":{}},{"action":"open_map","payload":{}}]}
            """);
        Check(events.Snapshot().Batch is { Failed: 1, Done: 0, Remaining: 1 },
            "unattempted steps marked as done");
        try { await Batch("""{"commands":[{"action":"save_project","payload":{}}]}"""); }
        catch (OperationCanceledException) { }
        Check(events.Snapshot() is { Current: null, History: [{ State: ActivityState.Cancelled }, ..] },
            "cancellation not finalized");
        for (var i = 0; i < 102; i++)
            await events.DispatchAsync("open_map", default, CancellationToken.None, Dispatch);
        Check(events.Snapshot().History.Length == SdkActivity.Capacity, "unbounded activity history");
        Check(events.Snapshot().Totals is { Actions: 107, Failed: 2 }, "totals lost after history eviction");
        events.ClearHistory();
        Check(events.Snapshot().Totals == new ActivityTotals(), "reset left stale totals");
    }
}
