# v1.0.0 — ArcGIS Pro Bridge for Codex

Windows x64 · ArcGIS Pro 3.6

## 简体中文

- 从空白项目或已保存的项目副本开始，加载图层、设置样式、生成可编辑的 A4 布局并导出。
- 支持直连 ArcGIS Pro 插件。默认仍为 `stdio`，需要直连时可选 `-Transport addin_http`。
- 批量执行地理处理、加载结果和符号化，连续读取数据时复用 ArcPy 进程。

下载下方的 `win-x64.zip` 安装包，解压后运行 `.\scripts\install.ps1`。升级时请同时更新插件和运行时，先重启 ArcGIS Pro，再重启 Codex。

## English

- Build an editable A4 layout from a blank project or a saved project copy, style layers and export the result.
- Connect directly to the ArcGIS Pro add-in with `-Transport addin_http`, or keep the default `stdio` connection.
- Process, load and style results in a single batch. Repeated data inspections reuse an ArcPy process.

Extract the `win-x64.zip` asset below and run `.\scripts\install.ps1`. Upgrade the add-in and runtime together, then restart ArcGIS Pro before Codex.
