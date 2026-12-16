using ArcGIS.Desktop.Core;
using ArcGIS.Desktop.Framework;
using ArcGIS.Desktop.Framework.Contracts;
using System.Windows.Threading;

namespace ArcGISCodexBridgeAddin;

internal sealed class ActivityDockPane : DockPane
{
    private const string PaneId = "ArcGISCodexBridgeAddin_Activity";
    private static int _pending;
    private static volatile bool _presented;
    private static volatile bool _connected;

    internal static void Connect(SdkActivity journal)
    {
        _connected = true;
        journal.Changed += RequestShow;
    }

    internal static void Disconnect(SdkActivity journal)
    {
        _connected = false;
        journal.Changed -= RequestShow;
    }

    // Called from the signed SDK dispatch, never synchronously wait for WPF.
    // On the Pro home screen the pane can only appear once a project is open.
    private static void RequestShow()
    {
        if (!_connected || _presented || Interlocked.Exchange(ref _pending, 1) != 0) return;
        try
        {
            FrameworkApplication.Current.Dispatcher.InvokeAsync(() =>
            {
                try
                {
                    if (_connected && !_presented && Project.Current != null) ShowPane(false);
                }
                catch (Exception) { /* Leave the manual button available. */ }
                finally { Interlocked.Exchange(ref _pending, 0); }
            }, DispatcherPriority.Background);
        }
        catch (Exception) { Interlocked.Exchange(ref _pending, 0); }
    }

    internal static void ShowPane(bool focus)
    {
        var pane = FrameworkApplication.DockPaneManager.Find(PaneId);
        if (pane is null) return;
        pane.Activate(focus);
        _presented = true;
    }

    internal static void MarkPresented() => _presented = true;
}

internal sealed class ShowActivityButton : Button
{
    protected override void OnClick() => ActivityDockPane.ShowPane(true);
}
