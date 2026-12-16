using System.IO;

namespace ArcGISCodexBridgeAddin;

/// Coalesce notifications. A timed rescan covers lost events and filesystems
/// with no notification support. Keep the signal if a job arrives during work.
internal sealed class QueueWake : IDisposable
{
    private readonly SemaphoreSlim _event = new(0, 1);
    private readonly FileSystemWatcher? _watcher;

    internal QueueWake(string path)
    {
        try
        {
            _watcher = new FileSystemWatcher(path, "*.json") { NotifyFilter = NotifyFilters.FileName };
            _watcher.Created += Signal;
            _watcher.Renamed += Signal;
            _watcher.EnableRaisingEvents = true;
        }
        catch (Exception)
        {
            _watcher?.Dispose();
            _watcher = null;
        }
    }

    private void Signal(object sender, FileSystemEventArgs e)
    {
        try { _event.Release(); }
        catch (SemaphoreFullException) { }
        catch (ObjectDisposedException) { }
    }

    internal Task<bool> WaitAsync(CancellationToken token, int timeoutMs = 250) =>
        _event.WaitAsync(timeoutMs, token);

    public void Dispose()
    {
        _watcher?.Dispose();
        _event.Dispose();
    }
}
