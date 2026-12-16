using System.Diagnostics;
using System.Text.Json;

namespace ArcGISCodexBridgeAddin;

internal enum ActivityState { Running, Done, Review, Failed, Skipped, Cancelled }

// Only display data crosses the SDK/UI boundary. Never retain a JsonElement,
// an SDK object, a credential, an exception, or a reference to a project.
internal sealed record ActivityItem(
    long Id, string Action, string Target, int Index, int Total, DateTime Started,
    ActivityState State, TimeSpan Duration, int? ToolPercent, string Detail);

internal sealed record BatchTotals(int Total, int Done = 0, int Failed = 0,
    int Skipped = 0, int Review = 0, int Cancelled = 0)
{
    internal int Remaining => Total - Done - Failed - Skipped - Review - Cancelled;
    internal BatchTotals Add(ActivityState state) => state switch
    {
        ActivityState.Done => this with { Done = Done + 1 },
        ActivityState.Failed => this with { Failed = Failed + 1 },
        ActivityState.Skipped => this with { Skipped = Skipped + 1 },
        ActivityState.Review => this with { Review = Review + 1 },
        ActivityState.Cancelled => this with { Cancelled = Cancelled + 1 },
        _ => this
    };
}

// Session totals survive log eviction. Only elapsed execution time is counted:
// not the gaps between requests, nor time spent waiting on the client.
internal sealed record ActivityTotals(long Actions = 0, long Failed = 0, TimeSpan Execution = default)
{
    internal ActivityTotals Add(ActivityItem? item) => item is null or { State: ActivityState.Skipped }
        ? this : new(Actions + 1, Failed + (item.State == ActivityState.Failed ? 1 : 0), Execution + item.Duration);
}

internal sealed record ActivitySnapshot(
    ActivityItem? Current, ActivityItem[] History, long Revision, BatchTotals? Batch, ActivityTotals Totals);

/// One journal per Pro process. Both transports serialize SDK work through the
/// same gate. Each callback captures a step ID, so a late GP event is harmless.
internal sealed class SdkActivity
{
    internal const int Capacity = 100;
    private readonly object _sync = new();
    private readonly Queue<ActivityItem> _history = new();
    private ActivityItem? _current;
    private BatchTotals? _batch;
    private ActivityTotals _totals = new();
    private long _sequence, _revision, _started;
    internal event Action? Changed;
    internal long Revision { get { lock (_sync) return _revision; } }

    internal ActivitySnapshot Snapshot()
    {
        lock (_sync)
        {
            var active = _current is null ? null : _current with { Duration = Stopwatch.GetElapsedTime(_started) };
            return new(active, _history.Reverse().ToArray(), _revision, _batch, _totals.Add(active));
        }
    }

    internal void ClearHistory()
    {
        lock (_sync)
        {
            _history.Clear();
            _totals = new();
            if (_current is null) _batch = null;
            _revision++;
        }
        Notify();
    }

    private void Notify()
    {
        // UI errors must not turn an already-executed write into a failed MCP call.
        try { Changed?.Invoke(); } catch (Exception) { }
    }

    internal static bool IsProbe(string action) => action is "status" or "capabilities";

    internal async Task<object> DispatchAsync(string action, JsonElement payload, CancellationToken token,
        Func<string, JsonElement, CancellationToken, ActivityStep?, Task<object>> dispatch)
    {
        // Batch steps own their entries, including partial failure.
        var step = action == "execute_batch" ? null : Begin(action, payload);
        try
        {
            var result = await dispatch(action, payload, token, step);
            step?.Completed(action, result);
            return result;
        }
        catch (Exception ex)
        {
            if (action == "execute_batch" && ex is not OperationCanceledException)
                step = Begin(action, default);
            step?.Failed(ex);
            throw;
        }
    }

    internal ActivityStep? Begin(string action, JsonElement payload, int index = 1, int total = 1)
    {
        if (IsProbe(action) && total == 1) return null;
        string target;
        try { target = ActivityText.Target(action, payload); }
        catch (Exception) { target = ""; }
        long id;
        lock (_sync)
        {
            id = ++_sequence;
            if (index == 1) _batch = total > 1 ? new BatchTotals(total) : null;
            _started = Stopwatch.GetTimestamp();
            _current = new(id, ActivityText.ActionId(action), target, index, total, DateTime.Now,
                ActivityState.Running, TimeSpan.Zero, null, "");
            _revision++;
        }
        Notify();
        return new(this, id);
    }

    internal void Update(long id, int? percent, string? message)
    {
        lock (_sync)
        {
            if (_current?.Id != id) return;
            var next = _current with
            {
                ToolPercent = percent ?? _current.ToolPercent,
                Detail = string.IsNullOrWhiteSpace(message) ? _current.Detail : message
            };
            if (_current == next) return;
            _current = next;
            _revision++;
        }
        Notify();
    }

    internal void Finish(long id, ActivityState state, string detail)
    {
        lock (_sync)
        {
            if (_current?.Id != id) return;
            if (_history.Count == Capacity) _history.Dequeue();
            var item = _current with { State = state, Duration = Stopwatch.GetElapsedTime(_started),
                ToolPercent = null, Detail = detail };
            _history.Enqueue(item);
            _totals = _totals.Add(item);
            _batch = _batch?.Add(state);
            _current = null;
            _revision++;
        }
        Notify();
    }
}

internal sealed class ActivityStep(SdkActivity journal, long id)
{
    internal void Progress(string name, object? value)
    {
        try
        {
            if (name == "OnProgressPos" && value is int percent and >= 0 and <= 100)
                journal.Update(id, percent, null);
            else if (name == "OnProgressMessage" && value is string text)
                journal.Update(id, null, ActivityText.Clean(text, 150));
        }
        catch (Exception) { /* A display callback cannot interrupt a tool. */ }
    }

    internal void Completed(string action, object result)
    {
        var state = ActivityState.Done;
        var detail = "";
        try
        {
            // Read only scalar properties on the returned DTO, not large CIM,
            // raster, query or selection results.
            object? Field(string key) => result.GetType().GetProperty(key)?.GetValue(result);
            if (Field("success") is false || Field("ok") is false || Field("failed") is true)
                state = ActivityState.Failed;
            else if (action == "validate_layout" &&
                     (Field("valid") is false || Field("warning_count") is int and > 0))
            {
                state = ActivityState.Review;
                detail = ActivityText.CheckCounts(Field("error_count") as int?, Field("warning_count") as int?);
            }
        }
        catch (Exception) { /* Optional result details only. */ }
        journal.Finish(id, state, detail);
    }

    internal void Failed(Exception error) => journal.Finish(id,
        error is OperationCanceledException ? ActivityState.Cancelled : ActivityState.Failed,
        error is OperationCanceledException ? "" : ActivityText.Error(error));

    internal void Skipped() => journal.Finish(id, ActivityState.Skipped, ActivityText.Dependency);
}
