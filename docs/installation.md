# Installation, upgrades and troubleshooting

Use **ArcGIS Pro 3.6 on Windows x64** with a licensed ArcGIS Python environment.
The MCP server also needs Python 3.10 or newer. ArcMap and ArcGIS Desktop 10.x
are not supported.

## Verify the download

Download the packaged ZIP and the matching SHA-256 file from
[GitHub Releases](https://github.com/MoZiBai/arcgis-pro-codex-bridge/releases/latest).
In PowerShell, open the folder with both downloads and run:

```powershell
$archive = 'arcgis-pro-codex-bridge-1.0.0-win-x64.zip'
$expected = ((Get-Content -LiteralPath "$archive.sha256" -Raw).Trim() -split '\s+')[0]
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expected) {
    throw 'SHA-256 mismatch. Do not install this archive.'
}
Expand-Archive -LiteralPath $archive -DestinationPath .
Set-Location -LiteralPath ([IO.Path]::GetFileNameWithoutExtension($archive))
```

请把安装包和校验文件放在同一目录，在该目录运行上述 PowerShell 命令。
校验通过后会解压并进入安装目录。校验失败时请停止安装，重新下载这两个文件。

## What the installer owns

The default installation root is:

```text
%LOCALAPPDATA%\ArcGISCodexBridge
```

It contains a stable MCP runtime, a machine-private `config.json`, a random
32-byte queue-signing key, a probe
utility, a versioned installation manifest, bounded data/output directories,
and the live-bridge queue. The installer also:

- installs the prebuilt ArcGIS Pro SDK Add-in included in a GitHub Release;
- builds the Add-in only when installing from source without a prebuilt package;
- writes one `mcp_servers.arcgis-pro` table to the user's global
  `~/.codex/config.toml`;
- preserves unrelated Codex settings and MCP servers;
- creates a timestamped configuration backup before changing an existing
  global config;
- leaves source editing, schema changes, deletion, publishing, external
  workflow actions, and generic Framework UI control disabled on new installs;
- authenticates jobs, results, and cancellation markers with HMAC-SHA256;
- disables inherited ACLs on the private configuration, signing key, and queue,
  granting access only to the current user, SYSTEM, and local Administrators.

The installed MCP points to the stable runtime rather than the Git clone, so
moving or deleting the source checkout does not break the registration.
The installer writes the active installation root to
`%LOCALAPPDATA%\ArcGISCodexBridge\install-location.json`. The Add-in follows
that locator to the stable private config and installed `runtime\worker.py`, so
custom `-InstallRoot` installations work without embedding a machine-specific
path in the Add-in. `ARCGIS_CODEX_BRIDGE_INSTALL_ROOT` and
`ARCGIS_CODEX_BRIDGE_QUEUE` remain explicit process-level overrides.

## Install

Save your work and close Pro before installing. Replace the sample folders
with the data directory to read and a separate directory for new outputs.
From the extracted directory, run:

```powershell
.\scripts\install.ps1 `
  -AllowedDataRoot 'C:\GISData' `
  -OutputRoot 'C:\GISOutput'
```

The Release package does not require Visual Studio, MSBuild, or the .NET SDK.
Its bundled `.esriAddinX` is version-checked and SHA-256 verified after copying.
The installed manifest records that exact package path and hash. A late install
failure restores the previous runtime, config, manifest, registration, locator,
and Add-in package instead of leaving a mixed-version installation.

If ArcGIS Pro is not installed under `C:\Program Files\ArcGIS\Pro`, pass
`-ArcGISProInstallDir` or set `ARCGIS_PRO_INSTALL_DIR`. The installer also
checks the ArcGIS Pro registry keys and an existing local development config.
When installing from a source checkout that has no `prebuilt` package, pass
`-MSBuild` if Visual Studio Build Tools cannot be discovered by `vswhere`.
An explicit package may be selected with `-AddinPackage`. Existing development settings can be migrated explicitly with
`-ImportConfig .\config.json`; because this imports the complete local policy,
review all safety switches first.

Start ArcGIS Pro and restart Codex. Look for `arcgis-pro` in the MCP server list.

## Upgrade

Use the new package's `.\scripts\install.ps1`. Unless you pass new settings, the
installer reuses the existing data roots, safety settings and connection mode.
Install the runtime and add-in together when the version changes. Restart Pro
first, then the MCP client. Keep the old ZIP if you need to reinstall it.

升级时请先保存项目并退出 Pro，在新版安装包中重新运行安装脚本。不传入新参数时，
会沿用已安装的数据目录、权限设置和连接方式。跨版本升级不要使用 `-SkipAddin`。

For a runtime-only update within the same version:

```powershell
.\scripts\install.ps1 -SkipAddin
```

This mode succeeds only when an existing Add-in has the same ID and version as
the MCP runtime, or when no Add-in is installed. It cannot leave a known
mixed-protocol installation.

## Building from source

Source checkouts require the .NET 8 SDK and Visual Studio 2022 Build Tools
with MSBuild, in addition to Pro 3.6. Run `.\scripts\build-release.ps1` from
the checkout to produce a ZIP and checksum under `dist`, or use the installer
directly to build and install. Use `-ArcGISProInstallDir` and `-MSBuild` to
specify non-default locations.

## Optional add-in HTTP mode

New installations use stdio. To connect directly to the Add-in instead:

```powershell
.\scripts\install.ps1 -Transport addin_http -HttpPort 6521 -AllowedDataRoot 'C:\GISData' -OutputRoot 'C:\GISOutput'
```

Start or restart Pro first, then restart the client. The installer creates one
`arcgis-pro` registration with a loopback URL and a local
[`http_headers_helper`](https://developers.openai.com/codex/mcp/).
This requires a client supporting that setting. No model API key or persistent
environment variable is needed. Use a local drive for Python and the runtime.
Keep the trailing slash in the endpoint URL. The port is only used in this mode.

If the port is occupied, select another port above 1024. For a client that lacks
the helper or for background use with Pro closed, switch back with
`.\scripts\install.ps1 -SkipAddin -Transport stdio`. Use `-SkipAddin` only with a
matching Add-in. Restart Pro and the client after changing transport. Omitting
`-Transport` preserves an existing installed setting. Both modes share the same
private policy and data roots. See [connection and batch details](live-bridge-protocol-v1.0.0.md).

## Status and diagnostics

The normal status check verifies the manifest, stable files, global MCP entry,
ArcGIS Pro 3.6, Add-in package, queue key and ACLs, MCP initialization, server
instructions, and required tool discovery without importing ArcPy:

```powershell
.\scripts\status.ps1
```

With the matching Add-in running, compare repeated compact status reads with
one read-only batch. This measures MCP client round trips, not model latency
or rendering. It does not open or edit a project.

```powershell
.\scripts\status.ps1 -BenchmarkSamples 20
```

The deeper diagnostic also starts the ArcPy worker:

```powershell
.\scripts\doctor.ps1
```

If Windows Security blocks ArcPy in the Codex sandbox, the MCP can retry only
that audited worker request through the currently open ArcGIS Pro Add-in. The
Add-in derives ArcGIS Python from the running Pro installation and accepts only
the installed `runtime\worker.py`; it does not add exclusions or execute an
arbitrary program. First inspect Protection History and repair ArcGIS Pro from
its official installer. Do not broadly exclude the ArcGIS installation
directory.

## Uninstall

Remove the global MCP registration and the owned installation directory:

```powershell
.\scripts\uninstall.ps1
```

The Add-in is retained by default. Remove its exact ID-scoped installation too
only when explicitly requested:

```powershell
.\scripts\uninstall.ps1 -RemoveAddin
```

Before deleting anything, `-RemoveAddin` verifies that the recorded package is
inside its owned directory and still matches the recorded ID and SHA-256. If it
was replaced after installation, uninstall stops without removing the MCP
registration, runtime, locator, or changed Add-in.

Restart Codex after uninstalling, and restart ArcGIS Pro if the Add-in was
removed.

## MCP routing boundary

The server returns MCP `instructions` during initialization. Codex is told to
use this server only for requests clearly involving ArcGIS Pro, ArcPy, GIS
datasets, spatial analysis, maps, layers, layouts, cartography,
geoprocessing, or the currently open ArcGIS Pro project. It is explicitly told
not to call the server for unrelated coding, ordinary files, web research,
office documents, or general questions.

This is the standard MCP routing mechanism, not a deterministic keyword hook.
The host model makes the final selection from the request, server instructions,
and individual tool descriptions. Safety gates still enforce what a selected
tool may do.
