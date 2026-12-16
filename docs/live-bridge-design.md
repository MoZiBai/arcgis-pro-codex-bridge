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
[protocol and examples](live-bridge-protocol-v1.0.0.md) and
[installation guide](installation.md).
