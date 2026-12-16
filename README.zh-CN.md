[English](README.md) · 简体中文

# ArcGIS Pro Bridge for Codex

[![Release](https://img.shields.io/github/v/release/MoZiBai/arcgis-pro-codex-bridge)](https://github.com/MoZiBai/arcgis-pro-codex-bridge/releases/latest)
[![CI](https://github.com/MoZiBai/arcgis-pro-codex-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/MoZiBai/arcgis-pro-codex-bridge/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

通过本地 MCP 服务和 ArcGIS Pro 插件，在 Codex 中处理 GIS 数据、制作地图和导出布局。
地图、图层和布局保存在 ArcGIS Pro 项目里，可以继续手动编辑。所有操作通过 ArcPy 和 Pro SDK 完成，无需模拟鼠标或键盘。

[下载 Windows 安装包](https://github.com/MoZiBai/arcgis-pro-codex-bridge/releases/latest) · [安装指南](docs/installation.md) · [1.1 更新说明](docs/release-v1.1.0.md)

![ArcGIS Pro 界面示意：左侧为内容窗格，中间是可编辑的地形三联图，右侧为 Codex SDK Activity 执行日志](docs/images/sdk-activity.png)

*界面示意图，使用虚构地形数据。右侧的 SDK Activity 窗格显示从数据处理到布局导出的执行记录。*

## 主要功能

- **查看数据**：扫描栅格、要素类和表格，检查坐标系、空间范围与属性字段。
- **空间分析**：串联多步地理处理，将结果直接加载到地图并设置样式。
- **制作地图**：从空白项目或项目副本开始，叠加分层设色、山体阴影、矢量图层和标注。
- **排版与导出**：添加原生地图框、图例、比例尺和指北针，预览后导出 PDF、PNG、TIFF 或 SVG。

## 快速开始

需要 Windows x64、已授权的 **ArcGIS Pro 3.6**、Python 3.10 或更高版本，以及 Codex。
部分地理处理工具需要相应的 ArcGIS 扩展许可。暂不支持 ArcMap 和 ArcGIS Desktop 10.x。

1. 保存工作并关闭 ArcGIS Pro。从 [Releases](https://github.com/MoZiBai/arcgis-pro-codex-bridge/releases/latest) 下载以 `win-x64.zip` 结尾的安装包和对应的 `.sha256` 文件。安装包已包含编译好的插件，不需要 Visual Studio。请勿下载 **Source code** 代替安装包。
2. [核对校验值](docs/installation.md#verify-the-download)并解压，在包含 `scripts` 的目录中打开 PowerShell。将示例路径替换为自己的数据目录和输出目录：

   ```powershell
   .\scripts\install.ps1 -AllowedDataRoot 'C:\GISData' -OutputRoot 'C:\GISOutput'
   ```

3. 启动 ArcGIS Pro，再重启 Codex。安装程序会自动注册名为 `arcgis-pro` 的 MCP 服务。可在同一目录运行 `.\scripts\status.ps1` 检查连接。

## 在 ArcGIS Pro 里查看执行进度

打开项目后，插件首次执行操作时会自动显示 **SDK Activity** 侧边栏。
可以查看批处理的当前步骤、耗时和结果，切换到“详情”查看失败原因。只有地理处理工具返回进度时才显示百分比。

关闭后可从 **加载项 → Codex → SDK Activity** 重新打开。窗格在内存中保留本次会话最近 100 条记录，
不显示单独的连接检查和在 Pro 外独立运行的后台 ArcPy 任务。

## 示例：制作一幅地形图

准备一份数字高程模型（DEM）和一份河流矢量数据。[制图工作流](docs/live-bridge-protocol-v1.1.0.md#live_build_map)可以新建 `.aprx` 项目，
为高程设色，生成独立的山体阴影图层，再叠加河流。默认先在 Pro 中打开地图，加载和设置图层后再切换到 A4 布局。

工作流支持输出 PNG 预览和 PDF。如果布局检查拦截了 PDF 导出，可打开已保存的项目和预览查看原因。
几何检查无法判断文字是否易读、画面是否均衡，正式使用前请检查成图。

## 连接方式

| 方式 | 适用场景 |
| --- | --- |
| `stdio`（默认） | 关闭 Pro 后仍可运行后台 ArcPy 任务。操作当前项目时需要打开 Pro。 |
| `addin_http` | 直接连接已打开的 Pro 插件，需客户端支持 `http_headers_helper`。 |

如需直连，在安装命令后加上 `-Transport addin_http`。使用时先启动 Pro，再启动客户端。
对话仍在客户端中进行，插件无需单独配置模型 API 密钥。

## 数据与升级

安装时指定允许读取的数据目录和输出目录。默认禁止修改源数据、变更数据结构、执行破坏性操作和对外发布。
项目副本仍可能引用原始数据集。

升级时运行新版安装包中的安装脚本，保持插件与运行时版本一致，然后重启两个应用。
自定义路径、故障排查、源码构建与卸载方法见[安装指南](docs/installation.md)。

## 相关链接

- [MCP 工具与调用示例](docs/live-bridge-protocol-v1.1.0.md)
- [功能与限制](https://github.com/MoZiBai/arcgis-pro-codex-bridge/blob/main/docs/capability-matrix.md)
- [反馈问题](https://github.com/MoZiBai/arcgis-pro-codex-bridge/issues)

## 许可证

本项目使用 [Apache-2.0](LICENSE) 许可证。ArcGIS Pro 及其 SDK 适用 Esri 的许可条款。
