# ArcGIS Pro live bridge design

The SDK Add-in operates on the open project. The Python runtime owns MCP
tool discovery, path and permission checks, job history, and batch planning.
It runs ArcPy separately for background tasks. No GUI automation is required.

- **stdio** (default): the client starts the runtime. Live operations travel
  through a signed file queue. Filesystem events wake the Add-in; periodic
  scans cover missed notifications. Background tools work without Pro open.
- **addin_http** (opt-in): the Add-in accepts authenticated MCP requests on
  loopback and starts a private Python runtime per session. Requests go to
  that runtime for the same checks. Signed SDK operations return over the
  child process pipes, without creating file queue jobs.

Both routes share the Add-in's serialized SDK dispatch. Batches keep dependent
steps inside Pro; a batch is not a transaction. A failed connection must not
silently retry a write over a different transport. See the
[protocol and examples](live-bridge-protocol-v1.1.0.md) and
[installation guide](installation.md).

## SDK Activity

In an open project, the first bridge action opens **Add-In → Codex → SDK Activity**.
Drag the pane out to float it. If you close it, use the same button to reopen it.
The log shows SDK calls, batch steps and tool results. **Details** shows the
target and any diagnostic message. A percentage appears only when Pro reports
one. Active time excludes gaps between calls. Probes and separate background
ArcPy jobs do not appear. The last 100 entries stay in memory; **Clear** resets
the history and counters without cancelling the current action.

项目打开后，首次桥接操作会显示 **SDK Activity** 窗格。拖出窗格即可悬浮；
关闭后可从加载项选项卡的 **Codex** 组重新打开。日志显示执行步骤和结果，
“详情”可查看操作对象和错误提示。只有工具返回百分比时才显示数值。
累计用时不含请求间隔。独立后台 ArcPy 任务和单独的连接探测不显示。
内存中保留最近 100 条记录，清空记录和统计不会中断当前操作。
