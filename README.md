English · [简体中文](README.zh-CN.md)

# ArcGIS Pro Bridge for Codex

[![Release](https://img.shields.io/github/v/release/MoZiBai/arcgis-pro-codex-bridge)](https://github.com/MoZiBai/arcgis-pro-codex-bridge/releases/latest)
[![CI](https://github.com/MoZiBai/arcgis-pro-codex-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/MoZiBai/arcgis-pro-codex-bridge/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

A local MCP server and ArcGIS Pro add-in for working with GIS data from Codex.
Run spatial analysis, build maps and export layouts while keeping the project
editable in ArcGIS Pro. The bridge uses ArcPy and the Pro SDK, without simulating
mouse clicks or keystrokes.

[Download for Windows](https://github.com/MoZiBai/arcgis-pro-codex-bridge/releases/latest) · [Installation guide](docs/installation.md) · [What's new in 1.1](docs/release-v1.1.0.md)

![ArcGIS Pro with the Contents pane on the left, an editable terrain layout in the center and the Codex SDK Activity log on the right](docs/images/sdk-activity.png)

*Illustration with sample terrain data. The SDK Activity pane on the right shows the steps behind the map.*

## What you can do

- **Explore data.** Inspect rasters, feature classes and tables. Check coordinate systems, extents and attributes before processing.
- **Run spatial analysis.** Chain geoprocessing steps, add the results to a map and style the new layers.
- **Build editable maps.** Start from a blank project or a copy. Combine elevation tints, hillshade, vector layers and labels.
- **Prepare layouts.** Add native map frames, legends, scale bars and north arrows. Preview the result and export to PDF, PNG, TIFF or SVG.

## Quick start

Requires Windows x64, a licensed **ArcGIS Pro 3.6** installation, Python 3.10+ and Codex.
Some geoprocessing tools require an ArcGIS extension. ArcMap and ArcGIS Desktop 10.x are not supported.

1. Save your work and close ArcGIS Pro. Download the `win-x64.zip` and its `.sha256` file from [Releases](https://github.com/MoZiBai/arcgis-pro-codex-bridge/releases/latest). Choose the packaged ZIP, not **Source code**. No Visual Studio installation is needed.
2. [Verify the checksum](docs/installation.md#verify-the-download), extract the ZIP and open PowerShell in the folder containing `scripts`. Replace the example paths with your input and output folders:

   ```powershell
   .\scripts\install.ps1 -AllowedDataRoot 'C:\GISData' -OutputRoot 'C:\GISOutput'
   ```

3. Start ArcGIS Pro, then restart Codex. The installer registers the server as `arcgis-pro`. To check the connection, run `.\scripts\status.ps1` from the same folder.

## Follow work in ArcGIS Pro

The **SDK Activity** pane opens when the bridge starts work in an open project.
Follow each batch step, see elapsed time and switch to **Details** to inspect a failure.
Geoprocessing tools show a percentage only when they report one.

Reopen the pane from **Add-In → Codex → SDK Activity**. It keeps the last 100
entries in memory for the current session. Standalone connection checks and
background ArcPy tasks outside Pro do not appear here.

## Example: a terrain map

With a DEM and a river layer in the input folder, the [map workflow](docs/live-bridge-protocol-v1.1.0.md#live_build_map)
can create a new `.aprx`, apply an elevation ramp, generate a separate hillshade layer
and add the rivers. By default, Pro opens the map during loading and switches to the
A4 layout when it is ready.

The workflow can save a PNG preview and a PDF. If a layout check blocks the PDF,
inspect the saved project and preview. Geometry checks cannot judge legibility or
visual balance. Review the map before publishing.

## Connection options

| Mode | When to use it |
| --- | --- |
| `stdio` (default) | Run background ArcPy tasks even with Pro closed. Live project operations still require Pro. |
| `addin_http` | Connect directly to the local add-in while Pro is open. Requires a client with `http_headers_helper` support. |

To use the direct connection, add `-Transport addin_http` to the installation command.
Start Pro before the client. Chat stays in the client; the add-in needs no separate model API key.

## Data and upgrades

The installer sets the allowed input folders and output root. Source editing, schema
changes, destructive tools and publishing are disabled by default. A project copy
can still reference the original datasets.

To upgrade, run the new package's installer and restart both applications. Keep the
runtime and add-in on the same version. See the [installation guide](docs/installation.md)
for custom paths, diagnostics, source builds and removal.

## Resources

- [MCP tools and examples](docs/live-bridge-protocol-v1.1.0.md)
- [Capabilities and limitations](https://github.com/MoZiBai/arcgis-pro-codex-bridge/blob/main/docs/capability-matrix.md)
- [Report an issue](https://github.com/MoZiBai/arcgis-pro-codex-bridge/issues)

## License

[Apache-2.0](LICENSE). ArcGIS Pro and its SDK are licensed separately by Esri.
