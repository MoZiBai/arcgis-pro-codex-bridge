# ArcGIS Pro Bridge 1.1 — MCP reference

## 连接 / Connection

默认 `stdio` 支持后台处理。可选 `addin_http` 由 Pro 插件监听本机，客户端需要支持
本地 HTTP 请求头助手。先启动 Pro，再启动客户端。直连模式下，Pro 关闭时 MCP 不可用。
切换连接或端口需要重启 Pro 和客户端，安装参数见 [安装说明](installation.md)。

The HTTP endpoint is **opt-in**. It implements [MCP Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
at `http://127.0.0.1:6521/mcp/` (configurable port), JSON responses, no SSE.
Each initialized session has its own policy process, history and reader. Idle
sessions expire after 30 minutes. Up to eight sessions share one SDK dispatch
gate with the signed file queue. Live jobs use private parent/child pipes,
HMAC-authenticated messages, a deadline, session and expected project identity.
Only the installer-configured runtime runs; HTTP cannot submit raw SDK frames.

The local credential helper verifies a per-launch host challenge and returns a
derived bearer credential to the client. Keep the signing key private. No token
is stored in the MCP registration. Do not expose or forward the local port.
Reusing one of the last 4,096 request IDs in a session is rejected. There is
no cross-session deduplication. A timeout or disconnect does not guarantee
rollback. Check state before retrying a write. HTTP health failures do not
replay a request through the file queue.

## 状态与数据 / Status and data

- `arcgis_status`: `mode=auto` tries a compact live status first. If Pro does
  not respond within two seconds it checks ArcPy. `mode=live` never imports
  ArcPy. `mode=arcpy` explicitly checks the Python runtime and license.
  `background_arcpy_available: null` means not checked. Use `live_bridge_status`
  for the full map, layer and layout inventory.
- A session lazily starts one reusable ArcPy reader for data discovery and
  inspection. It resets environments, clears workspace cache after dataset reads
  and retires on error, after 200 requests or after `arcpy_idle_seconds`
  (default 300). Set `reuse_arcpy_reader=false` for one-shot mode. Background
  writes, exports and arbitrary GP operations do not share the reader.
- `live_run_geoprocessing_tool` accepts positional and named parameters. The
  runtime resolves names to [SDK positions](https://pro.arcgis.com/en/pro-app/3.6/sdk/api-reference/conceptdocs/docs/ProConcepts-Geoprocessing.html).
  Buffer, Clip, CopyFeatures, GetCount and 3D HillShade have built-in 3.6
  signatures. Other tools use the installed ArcPy registry, cached per session.
  Use absolute output paths under the output root. To load into a nonactive map,
  disable automatic GP output loading and specify the map on `add_data`.

## live_build_map

从 Pro 首页新建项目使用 `blank`。已打开项目时，请先保存项目并提交或放弃数据编辑，再使用
`copy` 另存为新项目。输入图层按从下到上的顺序排列，输出路径相对于安装时指定的输出目录。
下面示例仅预览执行计划。请先检查输入的坐标系、高程范围和单位，再调整参数并将 `dry_run` 改为 `false`。

Use `blank` on the Pro home screen or `copy` with a saved project that has no pending
changes or edits. Copy mode switches Pro to the new project. Use new map and
layout names. Output filenames must be unused and under the output root.

The following MCP arguments describe a dry run. The example assumes a DEM with
horizontal and vertical units in metres, a range of 0–2,800 m and a 3D Analyst
license for hillshade. Inspect the actual datasets before setting these values.
Omit `hillshade` if the extension is unavailable. Layers are listed bottom to top.

```json
{
  "project_mode": "blank",
  "output_aprx": "Terrain/Terrain.aprx",
  "map_name": "Terrain",
  "layout_name": "Terrain - A4",
  "layers": [
    {
      "path": "C:\\GISData\\elevation.tif",
      "name": "Elevation (m)",
      "kind": "raster",
      "elevation": {"minimum": 0, "maximum": 2800},
      "hillshade": {"output": "Terrain/shade.tif", "z_factor": 1}
    },
    {
      "path": "C:\\GISData\\rivers.shp",
      "name": "Rivers",
      "kind": "vector",
      "symbol": {"color": "#165678", "width": 1.05}
    }
  ],
  "preview_png": "Terrain/preview.png",
  "output_pdf": "Terrain/map.pdf",
  "dry_run": true
}
```

`dry_run: true` checks the plan without opening Pro or creating outputs. To execute
the plan, set `dry_run` to `false`. The new map opens during loading and the layout
opens after styling. Set `open_map: false` for just the layout. Setting
`open_layout: false` suppresses both views unless `open_map: true` is supplied.

The workflow checks the native surrounds and can reposition the legend and
scale bar once. A blocked PDF can leave a saved project and preview for review.
Inspect `quality.export_blockers` and `outputs` before retrying. A failure does not
roll back completed steps. Keep the input data available: an `.aprx` stores
references, not a bundled copy of every dataset.

## 执行日志 / SDK Activity

在已打开的项目中，首次执行桥接操作时会显示 **SDK Activity**。从“加载项”选项卡的
**Codex** 组可重新打开。切换至“详情”查看各步结果。清空会重置记录和统计，不会取消任务。

Both transports share the same in-process pane. It shows SDK calls and batch steps
even when `compact` suppresses intermediate results. A geoprocessing percentage
is shown only when the tool reports one. Standalone status and capabilities
checks, and background ArcPy jobs outside Pro, do not populate the log. The last
100 entries are kept in memory. Active time does not include gaps between requests.

## 耗时 / Timing

`arcgis_job_status` and `arcgis_job_history` report cumulative `timings_ms` for
the phases observed in a job. `live_roundtrip` is measured by the policy worker
and includes `sdk_dispatch` (the Add-in callback, including SDK scheduling).
`reader_cold`, `reader_warm` or `worker_oneshot` include `arcpy_import` and
`arcpy_action` where available. These are nested, not additive. They exclude
AI reasoning, client overhead and any later map repaint. Failed or interrupted
work can have incomplete timings.

## 一个请求完成多步 / Ordered SDK batch

`live_execute_batch` 最多 100 步，序号从 1 开始。示例中的道路图层需已存在；
请替换地图名和输出路径。第 2 步使用第 1 步声明的输出；第 3 步绑定第 2 步创建的图层。

```json
{
  "commands": [
    {"action": "run_geoprocessing", "payload": {
      "tool": "analysis.Buffer", "add_outputs_to_map": false,
      "kwargs": {"in_features": "Roads", "out_feature_class": "C:\\GISOutput\\buffer.shp",
                 "buffer_distance_or_field": "50 Meters"}
    }},
    {"action": "add_data", "payload": {"map_name": "Map", "data_paths": ["C:\\GISOutput\\buffer.shp"]}},
    {"action": "apply_symbology", "layer_from_step": 2, "payload": {"preset": "buffer"}}
  ],
  "compact": true
}
```

The planner binds exact declared GP outputs; arbitrary result interpolation is
not supported. `layer_from_step` accepts a prior single-dataset add, checks the
actual map and layer identity, and supports styling, labels, rename, zoom and
reordering. Declare additional dependencies with `depends_on: [1, 2]`.
With `continue_on_error=true`, dependent steps are skipped but unrelated steps
can run. A failed batch reports `isError=true` with step results, not a rollback.
`compact=true` omits successful intermediate result bodies. For gated export
use `live_export_layout` separately. The runtime and Add-in must match for batches.
