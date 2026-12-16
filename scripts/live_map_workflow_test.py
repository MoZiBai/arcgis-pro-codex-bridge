"""Opt-in, real Pro test. Only accepts a new synthetic fixture under outputs."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from mcp_probe import PluginClient, probe


def recipe(folder):
    inputs = folder / "inputs"
    return {
        "project_mode": "blank",
        "output_aprx": str(folder / "Terrain.aprx"),
        "map_name": "Synthetic terrain", "layout_name": "Terrain - A4",
        "layers": [
            {"path": str(inputs / "relief.tif"), "name": "Elevation (m)", "kind": "raster",
             "elevation": {"minimum": 0, "maximum": 2800, "gamma": 1.05,
                           "color_stops": ["#87B3A3", "#B3CDA2", "#D6D6AA", "#E5CF9F",
                                           "#D5A477", "#B77F60", "#895957", "#F3F0DD"]},
             "hillshade": {"output": str(folder / "hillshade.tif"),
                           "z_factor": 1, "azimuth": 315, "altitude": 45, "transparency": 30}},
            {"path": str(inputs / "stream.shp"), "name": "River", "kind": "vector",
             "symbol": {"color": "#165678", "width": 1.05}, "legend": False},
        ],
        "orientation": "landscape", "scale_division_km": 20, "extent_layer": "Elevation (m)",
        "preview_png": str(folder / "Terrain.png"), "output_pdf": str(folder / "Terrain.pdf"),
        "open_layout": True, "dpi": 300,
    }


def fingerprint(inputs):
    return {name: hashlib.sha256((inputs / name).read_bytes()).hexdigest()
            for name in ("relief.tif", "stream.prj", "stream.shp", "stream.shx", "stream.dbf")}


def check(client, name, args):
    result = client.request("tools/call", {"name": name, "arguments": args})
    return json.loads(result["content"][0]["text"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("name", help="New folder made by create_map_workflow_fixture.py")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--execute", action="store_true", help="Switch from Pro home to the new project")
    parser.add_argument("--copy", action="store_true", help="Test Save As from this fixture's clean Terrain.aprx")
    options = parser.parse_args()
    root = (Path(__file__).resolve().parents[1] / "outputs").resolve()
    folder = (root / options.name).resolve()
    if folder.parent != root or not options.name.replace("_", "").isalnum() or not folder.is_dir():
        raise ValueError("Use an existing fixture immediately under outputs")
    args = recipe(folder)
    if options.copy:
        args.update(project_mode="copy", output_aprx=str(folder / "MapStudy.aprx"),
                    map_name="Model valley", layout_name="Map study - A4",
                    output_pdf=str(folder / "MapStudy.pdf"), preview_png=str(folder / "MapStudy.png"))
        args["layers"][0]["hillshade"]["output"] = str(folder / "shaded_relief.tif")
    before = fingerprint(folder / "inputs")
    client = PluginClient(options.config, 210)
    try:
        print(json.dumps(probe(client)), flush=True)
        status = check(client, "arcgis_status", {"mode": "live"})
        if options.copy:
            if not status["project_loaded"] or Path(status["project"]) != folder / "Terrain.aprx":
                raise ValueError("Copy test requires the exact synthetic project")
        elif status["project_loaded"]:
            raise ValueError("Start at Pro home; never close a user's project")
        plan = check(client, "live_build_map", dict(args, dry_run=True))["plan"]
        print("dry run:", [c["action"] for c in plan["build"]], flush=True)
        if not options.execute:
            return 0
        # Read the raw tool result on an MCP tool-level error as well. Never
        # retry a mutation or print request headers / full input configuration.
        start = time.monotonic()
        rid = client._next_id
        client._next_id += 1
        status, _, body = client._send("POST", {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
            "params": {"name": "live_build_map", "arguments": args}})
        wall_ms = round((time.monotonic() - start) * 1000, 1)
        if status != 200:
            raise RuntimeError(f"HTTP {status}; check Pro before retrying")
        reply = json.loads(body)
        if reply["id"] != rid or "result" not in reply:
            raise RuntimeError("Bad MCP reply; check Pro before retrying")
        mcp = reply["result"]
        result = json.loads(mcp["content"][0]["text"])
        print("single live_build_map request (ms):", wall_ms)
        print(json.dumps({k:v for k,v in result.items() if k not in {"steps", "quality"}}, ensure_ascii=True))
        print("steps:", [(s["index"], s["action"], s["elapsed_ms"]) for s in result.get("steps", [])])
        print("quality:", {k:v for k,v in result.get("quality", {}).items()
                           if k in {"export_blockers", "warning_count", "error_count", "surrounds"}}, flush=True)
        history = check(client, "arcgis_job_history", {"limit": 4})["jobs"]
        job = next(j for j in history if j["tool"] == "live_build_map")
        print("job:", job["status"], "internal timings (ms):", job["timings_ms"])
        if mcp.get("isError") or not result["ok"] or job["status"] != "completed":
            return 1
        if len(result["outputs"]) != 4 or result["layer_count"] != 3 or not result["project_saved"]:
            raise RuntimeError("Missing map artifacts")
        return 0
    finally:
        client.close()
        if before != fingerprint(folder / "inputs"):
            raise RuntimeError("Synthetic dataset content changed")
        print("Input content unchanged")


if __name__ == "__main__":
    raise SystemExit(main())
