using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
using static ArcGISCodexBridgeAddin.ActivityText;

namespace ArcGISCodexBridgeAddin;

public partial class ActivityDockPaneView : UserControl
{
    private readonly DispatcherTimer _refresh;
    private readonly SdkActivity _journal = BridgeModule.Activities;
    private bool _watching;
    private int _queued;
    private long _lastHistory = -1;
    private long _lastActive = -1;
    private readonly DataTemplate _cards;
    private bool _details;
    private long _revision = -1;

    public ActivityDockPaneView()
    {
        _refresh = new DispatcherTimer(DispatcherPriority.Background, Dispatcher)
        {
            Interval = TimeSpan.FromMilliseconds(200)
        };
        _refresh.Tick += Tick;
        InitializeComponent();
        _cards = Rows.ItemTemplate;
        Clear.Content = T("清空", "Clear");
        Clear.ToolTip = T("清空记录和统计，不中断当前操作", "Clear history and totals without cancelling the current action");
        Footer.ToolTip = T("只累计实际执行时间 · 此会话保留最近 100 条记录",
            "Active time only · Last 100 entries in this session");
        SetMode();
    }

    private void Start(object sender, RoutedEventArgs e) => Watch(IsVisible);
    private void Stop(object sender, RoutedEventArgs e) => Watch(false);
    private void VisibilityChanged(object sender, DependencyPropertyChangedEventArgs e) => Watch(IsLoaded && IsVisible);

    private void Watch(bool show)
    {
        if (show == _watching) return;
        _watching = show;
        if (show)
        {
            ActivityDockPane.MarkPresented();
            _journal.Changed += RequestRefresh;
            Refresh();
        }
        else
        {
            _journal.Changed -= RequestRefresh;
            _refresh.Stop();
            Meter.IsIndeterminate = false;
            Interlocked.Exchange(ref _queued, 0);
        }
    }

    // Worker callbacks never access controls or wait on the UI. Coalesce
    // bursts into a single refresh and stop the clock when nothing is active.
    private void RequestRefresh()
    {
        if (Interlocked.Exchange(ref _queued, 1) != 0) return;
        Dispatcher.InvokeAsync(() =>
        {
            if (_watching && !_refresh.IsEnabled) Refresh();
        }, DispatcherPriority.Background);
    }

    private void ClearHistory(object sender, RoutedEventArgs e) => _journal.ClearHistory();
    private void ToggleView(object sender, RoutedEventArgs e)
    {
        _details = !_details;
        SetMode();
        _revision = _lastHistory = -1;
        Refresh();
    }

    private void SetMode()
    {
        Recent.Text = _details ? T("操作详情", "Details") : T("执行日志", "Activity log");
        SwitchView.Content = _details ? T("日志", "Log") : T("详情", "Details");
        Rows.ItemTemplate = _details ? _cards : (DataTemplate)Resources["Trace"];
    }
    private void Tick(object? sender, EventArgs args) => Refresh();

    private static Visibility Show(bool visible) => visible ? Visibility.Visible : Visibility.Collapsed;
    private static string Duration(TimeSpan value) => value.TotalMilliseconds < 1 ? "<1 ms" : value.TotalSeconds < 1
        ? $"{(int)value.TotalMilliseconds} ms" : value.TotalMinutes < 1
        ? $"{value.TotalSeconds:0.0} s" : $"{(int)value.TotalMinutes}:{value.Seconds:00}";

    private static string Counter(ActivityItem item) => item.Total > 1 ? $" · {item.Index}/{item.Total}" : "";

    private static object Row(ActivityItem item) => new
    {
        Clock = item.Started.ToString("HH:mm:ss"),
        Command = Command(item),
        Result = State(item.State) +
            (item.State is ActivityState.Running or ActivityState.Skipped ? "" : " · " + Duration(item.Duration)) +
            (item.Target.Length != 0 && item.Action != "run_geoprocessing" ? " · " + item.Target : ""),
        HasNote = item.Detail.Length > 0,
        Title = Title(item.Action),
        Key = item.Action,
        item.Target,
        HasTarget = Show(item.Target.Length > 0),
        Message = item.Detail,
        HasMessage = Show(item.Detail.Length > 0),
        Duration = Duration(item.Duration),
        Meta = $"{item.Started:HH:mm:ss} · {State(item.State)}{Counter(item)}",
        Accent = item.State switch
        {
            ActivityState.Done => "#269477",
            ActivityState.Failed => "#D95449",
            ActivityState.Review => "#CA8D25",
            ActivityState.Running => "#398BD5",
            _ => "#8294A4"
        }
    };

    private void Refresh()
    {
        if (!_watching) return;
        var snapshot = _journal.Snapshot();
        if (snapshot.Current is null) _refresh.Stop();
        else _refresh.Start();
        // Re-arm before checking for changes made while reading the snapshot.
        Interlocked.Exchange(ref _queued, 0);
        if (_journal.Revision != snapshot.Revision) RequestRefresh();
        var latest = snapshot.History.FirstOrDefault();
        var active = snapshot.Current;
        var item = active ?? latest;
        Elapsed.Text = item is null ? "" : Duration(item.Duration);
        Footer.Text = Statistics(snapshot.Totals);
        if (_revision == snapshot.Revision && (active is null || Meter.IsIndeterminate == (active.ToolPercent is null))) return;
        _revision = snapshot.Revision;
        Status.Text = item is null ? T("就绪", "Ready") :
            (active is null ? T("上一步 · ", "Last step · ") : "") +
            State(item.State) + Counter(item) + (item.ToolPercent is int p ? $" · {p}%" : "");
        CurrentTitle.Text = item is null ? T("等待 SDK 操作", "Waiting for SDK activity") : Title(item.Action);
        CurrentTarget.Text = item?.Target ?? "";
        CurrentTarget.Visibility = Show(CurrentTarget.Text.Length > 0);
        CurrentDetail.Text = item?.Detail ?? "";
        CurrentDetail.Visibility = Show(CurrentDetail.Text.Length > 0);
        CurrentKey.Text = item?.Action ?? "";
        CurrentKey.Visibility = Show(item != null);
        BatchSummary.Text = Summary(snapshot.Batch, active != null);
        BatchSummary.Visibility = Show(BatchSummary.Text.Length > 0);
        Meter.Visibility = Show(active != null);
        Meter.IsIndeterminate = active != null && active.ToolPercent == null;
        Meter.Value = active?.ToolPercent ?? 0;
        if (_lastHistory == (latest?.Id ?? 0) && _lastActive == (active?.Id ?? 0)) return;
        var reset = _lastHistory < 0;
        _lastHistory = latest?.Id ?? 0;
        _lastActive = active?.Id ?? 0;
        var offset = HistoryScroll.VerticalOffset;
        var follow = reset || HistoryScroll.ScrollableHeight - offset <= 3;
        IEnumerable<ActivityItem> entries = snapshot.History;
        if (!_details)
        {
            entries = entries.Reverse();
            if (active != null) entries = entries.Append(active);
        }
        Rows.ItemsSource = entries.Select(Row).ToArray();
        if (!_details && follow) HistoryScroll.ScrollToEnd();
        else HistoryScroll.ScrollToVerticalOffset(reset ? 0 : offset);
        Clear.IsEnabled = latest is not null;
    }
}
