"""Compile a bounded, non-overwriting map recipe to existing Pro SDK actions.

One MCP request, not a user-supplied script. Keep the decisions that require
observing a real result (project switch and layout checks) in the runtime.
"""
from __future__ import annotations

import math
import re
import time
from pathlib import Path
from typing import Any


def _object(properties, *required):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


_PATH = {"type": "string", "minLength": 1}
_NAME = {"type": "string", "minLength": 1, "maxLength": 128}
_FLAG = {"type": "boolean"}
_COLOR = {"type": "string", "pattern": "^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$"}
_PERCENT = {"type": "number", "minimum": 0, "maximum": 100}
_POSITIVE = {"type": "number", "exclusiveMinimum": 0}
_RAMP = ["#315F55", "#71966D", "#B9C58C", "#E3D195", "#D4A273", "#996754", "#FAF3E7"]
_LAYER = _object({
    "path": dict(_PATH, description="Absolute path to a local dataset. List layers bottom to top."),
    "name": _NAME,
    "kind": {"type": "string", "enum": ["raster", "vector"]},
    "legend": dict(_FLAG, default=True),
    "transparency": _PERCENT,
    "elevation": _object({
        "minimum": {"type": "number"}, "maximum": {"type": "number"},
        "color_stops": {"type": "array", "minItems": 2, "maxItems": 32, "items": _COLOR},
        "gamma": _POSITIVE, "heading": _NAME,
    }, "minimum", "maximum"),
    "hillshade": _object({
        "output": dict(_PATH, description="New .tif, .tiff or .img. Uses 3D Analyst HillShade."),
        "z_factor": dict(_POSITIVE, description="Choose for the DEM horizontal and vertical units."),
        "azimuth": {"type": "number", "minimum": 0, "maximum": 360, "default": 315},
        "altitude": {"type": "number", "exclusiveMinimum": 0, "maximum": 90, "default": 45},
        "model_shadows": _FLAG, "transparency": _PERCENT,
    }, "output", "z_factor"),
    "symbol": _object({"color": _COLOR, "outline_color": _COLOR, "width": _POSITIVE,
                       "size": _POSITIVE}),
}, "path", "name", "kind")

TOOL = {
    "name": "live_build_map",
    "description": (
        "Build one editable project from inspected inputs in one call: create blank from Pro home "
        "or Save As a clean open project, add a NEW map, style layers, optionally derive hillshade, "
        "create native A4 layout, validate, save, preview and export. No overwrites. "
        "Output paths are absolute or relative to the output root. Check results before retrying. "
        "dry_run only plans; it neither contacts Pro nor creates directories."
    ),
    "inputSchema": _object({
        "project_mode": {"type": "string", "enum": ["blank", "copy"],
                         "description": "blank requires no open project; copy switches Pro to a new copy."},
        "output_aprx": _PATH,
        "map_name": _NAME, "layout_name": _NAME,
        "layers": {"type": "array", "items": _LAYER, "minItems": 1, "maxItems": 12,
                   "description": "Bottom to top. Raster: optional elevation and hillshade. Vector: simple symbol."},
        "extent_layer": dict(_NAME, description="Layer to frame; defaults to the first input."),
        "scale_factor": {"type": "number", "minimum": 1, "maximum": 10, "default": 1.04},
        "orientation": {"type": "string", "enum": ["landscape", "portrait"], "default": "landscape"},
        "scale_division_km": dict(_POSITIVE, description="Optional fixed division length, e.g. 50 km."),
        "legend_corner": {"type": "string", "enum": ["bottom_left", "bottom_right"],
                          "default": "bottom_right"},
        "preview_png": dict(_PATH, description="Optional 120 dpi review PNG, including on quality failure."),
        "output_pdf": dict(_PATH, description="Optional PDF. Only exported after successful layout checks."),
        "dpi": {"type": "integer", "minimum": 72, "maximum": 1200, "default": 300},
        "open_map": dict(_FLAG, description="Show the new map during loading and styling. Defaults to open_layout (true)."),
        "open_layout": dict(_FLAG, default=True), "dry_run": dict(_FLAG, default=False),
    }, "project_mode", "output_aprx", "map_name", "layout_name", "layers"),
}


def _check(value, spec, key="plan"):
    # MCP callers can bypass client-side schema checks. This small schema is
    # deliberately closed: recipes cannot inject action names, paths or flags.
    kind = spec["type"]
    if kind == "object":
        if not isinstance(value, dict):
            raise ValueError(f"{key} must be an object")
        unknown = set(value) - spec["properties"].keys()
        missing = set(spec["required"]) - value.keys()
        if unknown or missing:
            raise ValueError(f"{key}: unexpected {sorted(unknown)}, missing {sorted(missing)}")
        for name, child in value.items():
            _check(child, spec["properties"][name], f"{key}.{name}")
    elif kind == "array":
        if not isinstance(value, list) or not spec["minItems"] <= len(value) <= spec["maxItems"]:
            raise ValueError(f"Invalid item count in {key}")
        for index, child in enumerate(value, 1):
            _check(child, spec["items"], f"{key}[{index}]")
    elif kind == "string":
        if (not isinstance(value, str) or not value.strip() or value.strip() != value
                or len(value) > spec.get("maxLength", 32767) or any(ord(c) < 32 for c in value)
                or ("pattern" in spec and not re.fullmatch(spec["pattern"], value))
                or ("enum" in spec and value not in spec["enum"])):
            raise ValueError(f"Invalid {key}")
    elif kind == "boolean":
        if type(value) is not bool:
            raise ValueError(f"{key} must be boolean")
    elif (type(value) not in (float, int) or (kind == "integer" and type(value) is not int)
          or not math.isfinite(value) or value <= spec.get("exclusiveMinimum", -math.inf)
          or not spec.get("minimum", -math.inf) <= value <= spec.get("maximum", math.inf)):
        raise ValueError(f"Invalid {key}")


def _bounds(left, bottom, right, top):
    return {"xmin": left, "ymin": bottom, "xmax": right, "ymax": top}


def _layout(args):
    w, h = (21.0, 29.7) if args.get("orientation") == "portrait" else (29.7, 21.0)
    legend_names = [layer["name"] for layer in args["layers"] if layer.get("legend", True)]
    x = 0.95 if args.get("legend_corner") == "bottom_left" else w - 5.35
    legend = {
        "layer_names": legend_names, "background": False, "show_title": False,
        "show_layer_name": len(legend_names) > 1, "show_heading": True,
        "bounds": _bounds(x, 2.0, x + 4.4, 6.3), "patch_width": 18,
    }
    bar = {"bounds": _bounds(w / 2 - 3.1, 0.34, w / 2 + 3.1, 1.22),
           "units": "Kilometers", "unit_label": "km", "divisions": 2, "subdivisions": 2}
    if "scale_division_km" in args:
        bar["division_value"] = args["scale_division_km"]
    return {
        "layout_name": args["layout_name"], "map_name": args["map_name"],
        "page_width": w, "page_height": h, "map_frame_bounds": _bounds(0.55, 1.55, w - 0.55, h - 0.55),
        "map_frame_border_width": 0.55, "map_frame_name": "Main",
        "extent_layer_name": args.get("extent_layer", args["layers"][0]["name"]),
        "scale_factor": args.get("scale_factor", 1.04),
        "north_arrow": {"bounds": _bounds(w - 2.3, h - 3.0, w - 1.05, h - 1.04)},
        "scale_bar": bar, "legend": legend if legend_names else False,
        "open_layout": args.get("open_layout", True),
    }


def _new_output(server, value, extensions):
    # A relative destination is always based at output_root, never the process CWD.
    path = Path(value)
    if (not path.is_absolute() and path.anchor) or ";" in value or ":" in value[len(path.drive):]:
        raise ValueError("Use an ordinary output filename or absolute path")
    path = server._output_path(str(server.output_root / path))
    if (path == server.output_root or path.suffix.lower() not in extensions
            or any(p.is_reserved() or p.name.endswith((".", " ")) for p in path.parents)
            or path.is_reserved()):
        raise ValueError(f"Expected a new output file ending in {extensions}")
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"Refusing to overwrite an existing output: {path.name}")
    return str(path)


def _layers(server, args, outputs):
    commands = []
    target = args["map_name"]

    def add(path, name, transparency, blend=None):
        commands.append({"action": "add_data", "payload": {"data_paths": [path], "map_name": target}})
        origin = len(commands)
        config = {"name": name, "visible": True, "transparency": transparency}
        if blend:
            config["blend_mode"] = blend
        commands.append({"action": "manage_layers", "layer_from_step": origin, "payload": config})
        if origin > 1:
            commands.append({"action": "reorder_layer", "layer_from_step": origin, "payload": {"position": "top"}})
        return origin

    for i, layer in enumerate(args["layers"], 1):
        path = Path(layer["path"])
        if not path.is_absolute() or ";" in str(path):
            raise ValueError(f"Layer {i} requires a single absolute dataset path")
        path = str(server._read_path(str(path)))
        origin = add(path, layer["name"], layer.get("transparency", 0))
        if layer["kind"] == "vector":
            if "hillshade" in layer or "elevation" in layer:
                raise ValueError(f"Layer {i}: terrain options require a raster")
            if "symbol" in layer:
                commands.append({"action": "apply_vector_symbology", "layer_from_step": origin,
                                 "payload": {"renderer": "simple", "symbol": layer["symbol"]}})
        elif "symbol" in layer:
            raise ValueError(f"Layer {i}: a feature symbol requires a vector")
        if "elevation" in layer:
            style = layer["elevation"]
            if style["minimum"] >= style["maximum"]:
                raise ValueError(f"Layer {i}: elevation maximum must exceed minimum")
            commands.append({"action": "apply_raster_symbology", "layer_from_step": origin,
                             "payload": {"colorizer": "stretch", "stretch_type": "minimum_maximum",
                                         "color_stops": _RAMP, "heading": layer["name"], **style}})
        if (args.get("open_map", args.get("open_layout", True))
                and layer["name"] == args.get("extent_layer", args["layers"][0]["name"])):
            commands.append({"action": "zoom_to_layer", "payload": {
                "map_name": target, "layer_name": layer["name"], "scale_factor": args.get("scale_factor", 1.04)}})
        if "hillshade" in layer:
            shade = layer["hillshade"]
            output = _new_output(server, shade["output"], (".tif", ".tiff", ".img"))
            outputs[f"hillshade_{i}"] = output
            commands.append({"action": "run_geoprocessing", "payload": {
                "tool": "ddd.HillShade", "args": [path, output, shade.get("azimuth", 315),
                    shade.get("altitude", 45), "SHADOWS" if shade.get("model_shadows") else "NO_SHADOWS",
                    shade["z_factor"]], "add_outputs_to_map": False, "overwrite_output": False}})
            index = add(output, f"Hillshade {i}", shade.get("transparency", 35), "Multiply")
            commands.append({"action": "apply_raster_symbology", "layer_from_step": index,
                             "payload": {"colorizer": "stretch", "stretch_type": "minimum_maximum",
                                         "minimum": 0, "maximum": 255, "color_stops": ["#000000", "#FFFFFF"]}})
    return commands


def compile_plan(server, args: dict[str, Any]):
    """Resolve and check every step before project creation. No SDK dispatch."""
    _check(args, TOOL["inputSchema"])
    names = [layer["name"] for layer in args["layers"]]
    if args.get("extent_layer", names[0]) not in names:
        raise ValueError("extent_layer must be a declared layer name")
    names.extend(f"Hillshade {i}" for i, layer in enumerate(args["layers"], 1) if "hillshade" in layer)
    if len(set(name.casefold() for name in names)) != len(names):
        raise ValueError("Layer names, including generated Hillshade names, must be unique")
    outputs = {"output_aprx": _new_output(server, args["output_aprx"], (".aprx",))}
    for key, suffix in (("preview_png", ".png"), ("output_pdf", ".pdf")):
        if key in args:
            outputs[key] = _new_output(server, args[key], (suffix,))
    copy = args["project_mode"] == "copy"
    open_map = args.get("open_map", args.get("open_layout", True))
    project = {"action": "save_project_as" if copy else "create_blank_project",
               "payload": {"output_aprx": outputs["output_aprx"], "overwrite": False}}
    if not copy:
        project["payload"].update(create_map=True, map_name=args["map_name"], basemap="None",
                                  create_layout=False, open_map=open_map)
    commands = _layers(server, args, outputs)
    if copy:
        commands.insert(0, {"action": "create_map", "payload": {
            "map_name": args["map_name"], "basemap": "None", "open_map": open_map}})
        for command in commands:
            if "layer_from_step" in command:
                command["layer_from_step"] += 1
    destinations = [Path(p) for p in outputs.values()]
    if (len(set(destinations)) != len(destinations)
            or any(parent in destinations for path in destinations for parent in path.parents)):
        raise ValueError("Each output must have its own non-overlapping file path")
    for path in destinations:
        if any(parent.exists() and not parent.is_dir() for parent in path.parents):
            raise ValueError("Output parent must be a directory")
    layout = _layout(args)
    required = ["north_arrow", "scale_bar"] + (["legend"] if layout["legend"] else [])
    commands.extend([
        {"action": "create_layout", "payload": layout},
        {"action": "validate_layout", "payload": {"layout_name": args["layout_name"],
                                                 "required_surrounds": required, "check_overlaps": True}},
    ])
    finish = [{"action": "save_project", "payload": {}}, {"action": "project_inventory", "payload": {}}]
    for key, dpi in (("preview_png", 120), ("output_pdf", args.get("dpi", 300))):
        if key in outputs:
            finish.append({"action": "export_layout", "payload": {
                "output_file": outputs[key], "layout_name": args["layout_name"], "dpi": dpi}})
    # Validate via the same policy as individual tools, preserving 1-based
    # bindings local to the middle batch rather than the whole recipe.
    return {"outputs": outputs, "project": server._prepare_batch([project], plan_only=True)[0],
            "build": server._prepare_batch(commands, plan_only=True),
            "align_after_build": ["legend", "scale_bar"] if layout["legend"] else ["scale_bar"],
            "finish": server._prepare_batch(finish, plan_only=True)}


def _alignment(report, layout, corner):
    """Use the actual Pro 3.6 surround sizes, not the requested rectangles.

    For the native elements created by LayoutActions, Legend is top-left
    anchored, ScaleBar is bottom-left. The report gives lower-left extents.
    Only adjust the generated elements; never accept a user element name.
    """
    frame = layout["map_frame_bounds"]
    updates = []
    for item in report["surrounds"]:
        kind = item["surround_type"]
        if kind not in {"scale_bar", "legend"} or not layout[kind]:
            continue
        width, height = item["width"], item["height"]
        if width <= 0 or height <= 0:
            continue
        if kind == "legend":
            x = frame["xmin"] + 0.37 if corner == "bottom_left" else frame["xmax"] - width - 0.37
            y = frame["ymin"] + 0.32
            if x < frame["xmin"] or x + width > frame["xmax"] or y + height > frame["ymax"]:
                continue
            target = {"x": x, "y": y + height}
        else:
            x = (layout["page_width"] - width) / 2
            y = item["y"]
            if x < 0.2:
                continue
            target = {"x": x}
        if abs(x - item["x"]) > 0.01 or abs(y - item["y"]) > 0.01:
            updates.append({"action": "update_layout_element", "payload": {
                "layout_name": layout["layout_name"], "element_name": item["name"], **target}})
    return updates


def _quality(report, layout):
    if (not isinstance(report, dict) or report.get("layout") != layout["layout_name"]
            or type(report.get("error_count")) is not int or report["error_count"] < 0
            or not isinstance(report.get("issues"), list)
            or not isinstance(report.get("surrounds"), list)
            or any(not isinstance(item, dict) for item in report["issues"] + report["surrounds"])):
        raise ValueError("Missing or malformed native layout quality report")
    blocked = []
    if report["error_count"] or report.get("valid") is not True:
        blocked.append("layout_errors")
    actual = {item["surround_type"]: item for item in report["surrounds"]}
    for kind in ("legend", "scale_bar", "north_arrow"):
        if layout[kind] and kind not in actual:
            blocked.append(f"missing_{kind}")
    if layout["legend"] and actual.get("legend", {}).get("legend_items") != len(layout["legend"]["layer_names"]):
        blocked.append("legend_item_count")
    # A surround intentionally inside the map frame is not a collision with
    # another surround. The SDK can resize both legends and scale bars.
    if any(issue.get("kind") == "overlap" for issue in report["issues"]):
        blocked.append("surround_collision")
    scale = actual.get("scale_bar")
    if scale and scale["y"] + scale["height"] >= layout["map_frame_bounds"]["ymin"]:
        blocked.append("scale_bar_outside_footer")
    return {**report, "export_blockers": blocked}


def _same_file(left, right):
    return isinstance(left, str) and Path(left).resolve(strict=False) == Path(right)


def _verify_output(path):
    output = Path(path)
    if not output.is_file() or output.stat().st_size <= 0:
        raise RuntimeError(f"Missing or empty output: {output.name}")
    signature = {".png": b"\x89PNG\r\n\x1a\n", ".pdf": b"%PDF-"}.get(output.suffix.lower())
    if signature:
        with output.open("rb") as stream:
            if stream.read(len(signature)) != signature:
                raise RuntimeError(f"Invalid export signature: {output.name}")


def run(server, args):
    plan = compile_plan(server, args)
    if args.get("dry_run", False):
        return {"ok": True, "dry_run": True, "plan": plan, "executed": False,
                "note": "Build step indices are local to build. PDF requires successful validation."}
    # The policy process is shared by other requests. A workflow keeps its own
    # signed reply identity, not the last project observed on another thread.
    server._request_local.building_map = True
    try:
        return _execute(server, args, plan)
    finally:
        server._request_local.building_map = False


def _execute(server, args, plan):
    outputs = plan["outputs"]
    aprx = outputs["output_aprx"]
    layout = plan["build"][-2]["payload"]
    result = {"ok": False, "project_mode": args["project_mode"], "map": args["map_name"],
              "layout": args["layout_name"], "outputs": {}, "steps": [], "project_saved": False,
              "source_data_modified": False, "automatic_rollback": False, "phase_ms": {}}
    stage = "preflight"
    identity = None

    def dispatch(action, payload, fraction, phase=None):
        nonlocal stage
        stage = phase or action
        server._check_cancelled()
        server._report_progress(stage, fraction)
        server._request_local.reply_identity = None
        started = time.perf_counter()
        try:
            response = server._run_live(action, payload, _expected_identity=identity)
        finally:
            result["phase_ms"][stage] = round(1000 * (time.perf_counter() - started), 2)
        signed = server._request_local.reply_identity
        if (not signed or not isinstance(response, dict)
                or (identity and signed[0] != identity[0])):
            raise RuntimeError("Invalid or changed Pro session; inspect the project before retrying")
        if stage == "inspect_source":
            # Pro may report an 8.3 source path. Compare canonical paths, but
            # retain the exact signed identity for the following Save As.
            source_path = Path(identity[1]).resolve(strict=False)
            if not _same_file(signed[1], source_path) or not _same_file(response.get("path"), source_path):
                raise RuntimeError("The original project changed before Save As")
        elif action != "status":
            if not _same_file(signed[1], aprx):
                raise RuntimeError("Pro is not using the requested output project")
        return response

    try:
        status = dispatch("status", {"compact": True}, 0.08)
        identity = server._request_local.reply_identity
        if status.get("protocol_version") != server.protocol_version:
            raise RuntimeError("A matching Add-in is required before creating a project")
        if args["project_mode"] == "copy":
            if status.get("available") is not True or not identity[1]:
                raise ValueError("copy requires a saved open project")
            current = dispatch("project_inventory", {}, 0.12, "inspect_source")
            if current.get("is_dirty") is not False or current.get("has_edits") is not False:
                raise ValueError("Save or discard outstanding changes yourself before using copy")
            for collection, name in (("maps", args["map_name"]), ("layouts", args["layout_name"])):
                if any(item["name"].casefold() == name.casefold() for item in current[collection]):
                    raise ValueError("Choose new map and layout names not in the source project")
        elif status.get("available") is not False or identity[1]:
            raise ValueError("blank requires the Pro home screen. Use copy to protect the open project.")
        stage = "prepare_outputs"
        for path in outputs.values():
            if server._write_path(path) != Path(path) or Path(path).exists():
                raise FileExistsError("Output path changed during preflight")
        project = plan["project"]
        created = dispatch(project["action"], project["payload"], 0.18)
        if (not _same_file(created.get("output_aprx"), aprx)
                or (args["project_mode"] == "copy" and created.get("success") is not True)
                or (args["project_mode"] == "blank" and created.get("path_verified") is not True)):
            raise RuntimeError("Failed to create or switch to the new project")
        _verify_output(aprx)
        identity = (identity[0], aprx)
        result["outputs"]["output_aprx"] = aprx
        commands = plan["build"]
        batch = dispatch("execute_batch", {"commands": commands, "compact": True,
                                           "continue_on_error": False}, 0.32, "build")
        for index, step in enumerate(batch["results"], 1):
            if index > len(commands) or step.get("index") != index or step.get("action") != commands[index-1]["action"]:
                raise RuntimeError("Mismatched step in Add-in reply")
            result["steps"].append({key: step[key] for key in ("index", "action", "ok", "elapsed_ms", "type")
                                    if key in step})
            if step.get("ok") is not True:
                stage = f"build[{index}] {step['action']}"
                raise RuntimeError(step.get("error") or "SDK action failed")
        if (batch.get("ok") is not True or len(batch["results"]) != len(commands)
                or batch.get("succeeded") != len(commands)):
            raise RuntimeError("Incomplete build batch")
        stage = "validate_layout"
        quality = _quality(batch["results"][-1]["result"], layout)
        result["quality"] = quality
        corner = args.get("legend_corner", "bottom_right")
        updates = _alignment(quality, layout, corner)
        if updates:
            # One bounded corrective pass, followed by another native check.
            # Never re-run data loading or geoprocessing to repair placement.
            changes = server._prepare_batch([*updates, commands[-1]], plan_only=True)
            aligned = dispatch("execute_batch", {"commands": changes, "compact": True,
                                                 "continue_on_error": False}, 0.60, "align_and_recheck")
            if (aligned.get("ok") is not True or aligned.get("succeeded") != len(changes)
                    or len(aligned["results"]) != len(changes)
                    or any(step.get("ok") is not True or step.get("index") != i
                           or step.get("action") != changes[i-1]["action"]
                           for i, step in enumerate(aligned["results"], 1))):
                raise RuntimeError("Native surround alignment or revalidation was incomplete")
            quality = _quality(aligned["results"][-1]["result"], layout)
            if _alignment(quality, layout, corner):
                quality["export_blockers"].append("alignment_unconfirmed")
            result["quality"] = quality
            result["aligned_elements"] = [c["payload"]["element_name"] for c in updates]
        for key, path in outputs.items():
            if key.startswith("hillshade_"):
                _verify_output(path)
                result["outputs"][key] = path
        # Persist the editable project and keep the preview available for
        # diagnosis, even if the quality gate blocks publication.
        for i, command in enumerate(plan["finish"]):
            action, payload = command["action"], command["payload"]
            file = payload.get("output_file")
            if file:
                key = "output_pdf" if file == outputs.get("output_pdf") else "preview_png"
                if key == "output_pdf" and quality["export_blockers"]:
                    continue
                stage = key
                if server._output_path(file) != Path(file) or Path(file).exists():
                    raise FileExistsError("Export destination is no longer free")
            response = dispatch(action, payload, 0.68 + 0.28 * i / len(plan["finish"]), key if file else action)
            if action == "save_project":
                if response.get("success") is not True or not _same_file(response.get("project"), aprx):
                    raise RuntimeError("The output project was not saved")
                _verify_output(aprx)
                result["project_saved"] = True
            elif action == "export_layout":
                if not _same_file(response.get("output"), file) or response.get("layout") != args["layout_name"]:
                    raise RuntimeError("Unexpected layout or export destination")
                _verify_output(file)
                result["outputs"][key] = file
            else:
                maps = [m for m in response["maps"] if m["name"] == args["map_name"]]
                pages = [p for p in response["layouts"] if p["name"] == args["layout_name"]]
                expected = sum(c["action"] == "add_data" for c in commands)
                if (not _same_file(response.get("path"), aprx) or len(maps) != 1 or len(pages) != 1
                        or maps[0]["layer_count"] != expected or not pages[0]["element_count"]):
                    raise RuntimeError("Verified inventory does not match the plan")
                result.update(layer_count=expected, element_count=pages[0]["element_count"])
        if quality["export_blockers"]:
            stage = "validate_layout"
            raise ValueError("Layout requires review. PDF export was not authorized by the quality check.")
        result["ok"] = True
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, IndexError) as exc:
        server._check_cancelled()
        result.update(failed_stage=stage, error=server.safe_error(exc),
                      recovery="Inspect the current project and output files. Do not automatically replay the plan.")
    return result
