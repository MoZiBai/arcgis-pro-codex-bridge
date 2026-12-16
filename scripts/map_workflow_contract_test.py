"""Map recipe planning, runtime safety and partial-failure contracts."""
from __future__ import annotations

import copy
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from arcpy_worker_fallback_contract_test import make_server
from src.arcgis_mcp.server import VERSION, TOOLS, RequestCancelled, _incomplete_plan
from src.arcgis_mcp.map_workflow import _alignment


class MapWorkflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.server = make_server(self.root)
        self.addCleanup(self.server.close)
        self.output = self.root / "output" / "example"
        self.raster = self.root / "data" / "input.tif"
        self.vector = self.root / "data" / "boundary.shp"
        for path in (self.vector, self.raster):
            path.write_bytes(b"source")
        self.args = {
            "project_mode": "blank", "output_aprx": "example/test.aprx",
            "map_name": "Study", "layout_name": "Sheet",
            "output_pdf": "example/demo.pdf", "preview_png": "example/check.png",
            "layers": [
                {"path": str(self.raster), "kind": "raster", "name": "Elevation",
                 "elevation": {"minimum": 0, "maximum": 1000},
                 "hillshade": {"output": "example/shade.tif", "z_factor": 1}},
                {"path": str(self.vector), "kind": "vector", "name": "Area", "legend": False,
                 "symbol": {"color": "#ffffff00", "width": 0.4}},
            ],
        }
        self.server._run_worker = Mock(side_effect=AssertionError("Unexpected ArcPy startup"))
        self.calls = []

    def plan(self, **options):
        return self.server.call_tool("live_build_map", dict(self.args, dry_run=True, **options))["plan"]

    def test_planning_has_no_side_effects(self):
        self.assertEqual(sum(t["name"] == "live_build_map" for t in TOOLS), 1)
        self.server._run_live = Mock(side_effect=AssertionError("Unexpected live call"))
        for mode in ("blank", "copy"):
            data = self.plan(project_mode=mode)
            build = data["build"]
            self.assertEqual(data["project"]["action"], "create_blank_project" if mode == "blank" else "save_project_as")
            self.assertEqual(build[-1]["action"], "validate_layout")
            self.assertEqual(build[-2]["payload"]["legend"]["layer_names"], ["Elevation"])
            for step in build:
                if "layer_from_step" in step:
                    origin = step["layer_from_step"]
                    self.assertEqual(build[origin-1]["action"], "add_data")
                    self.assertEqual(step["depends_on"], [origin])
            gp_index = next(i for i, step in enumerate(build, 1) if step["action"] == "run_geoprocessing")
            self.assertEqual(build[gp_index]["depends_on"], [gp_index])
            self.assertFalse(build[gp_index-1]["payload"]["overwrite_output"])
            self.assertEqual(build[gp_index-1]["payload"]["args"][0], str(self.raster))
        self.assertFalse(self.output.exists())

    def test_visible_workflow_opens_map_before_processing_and_layout_last(self):
        for mode in ("blank", "copy"):
            for options, visible, switch in (({}, True, True), ({"open_layout": False}, False, False),
                    ({"open_map": False}, False, True), ({"open_map": True, "open_layout": False}, True, False)):
                with self.subTest(mode=mode, options=options):
                    plan = self.plan(project_mode=mode, **options)
                    steps = [plan["project"], *plan["build"]]
                    actions = [s["action"] for s in steps]
                    create = steps[0 if mode == "blank" else 1]
                    self.assertIs(create["payload"]["open_map"], visible)
                    self.assertIs(steps[-2]["payload"]["open_layout"], switch)
                    self.assertEqual(actions.count("zoom_to_layer"), int(visible))
                    if visible:
                        zoom = actions.index("zoom_to_layer")
                        self.assertLess(actions.index("apply_raster_symbology"), zoom)
                        self.assertLess(zoom, actions.index("run_geoprocessing"))
                        self.assertEqual(steps[zoom]["payload"]["layer_name"], "Elevation")
        plan = self.plan(extent_layer="Area", scale_factor=1.2)
        zooms = [s["payload"] for s in plan["build"] if s["action"] == "zoom_to_layer"]
        self.assertEqual(zooms, [{"map_name": "Study", "layer_name": "Area", "scale_factor": 1.2}])

    def test_refuse_unsafe_or_invalid_arguments(self):
        for overrides in ({"output_pdf": "../escape.pdf"}, {"output_aprx": "wrong.txt"},
                          {"project_mode": "active"}, {"extent_layer": "missing"},
                          {"dpi": True}, {"overwrite": True}, {"scale_factor": float("nan")},
                          {"open_layout": "false"}, {"open_map": 1}, {"preview_png": "example/test.aprx/p.png"}):
            with self.subTest(overrides=overrides), self.assertRaises((PermissionError, ValueError)):
                self.plan(**overrides)
        for patch in ({"kind": "vector"}, {"name": "AREA"}, {"name": "Hillshade 1"},
                      {"elevation": {"minimum": 9, "maximum": 1}},
                      {"hillshade": {"output": str(self.raster), "z_factor": 1}},
                      {"hillshade": {"output": "test.tif"}},
                      {"action": "delete_features"}, {"path": str(self.root / "other.tif")}):
            layers = copy.deepcopy(self.args["layers"])
            layers[0].update(patch)
            with self.subTest(patch=patch), self.assertRaises((PermissionError, ValueError)):
                self.plan(layers=layers)
        self.assertFalse(self.output.exists())

    def test_no_overwrites(self):
        self.output.mkdir()
        self.server._run_live = Mock(side_effect=AssertionError("Dispatched before preflight"))
        for name in ("demo.pdf", "check.png", "test.aprx", "shade.tif"):
            path = self.output / name
            path.write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                self.server.call_tool("live_build_map", self.args)
            self.assertEqual(path.read_bytes(), b"existing")
            path.unlink()

    def test_vector_only_and_portrait(self):
        layout = self.plan(layers=self.args["layers"][1:], orientation="portrait")["build"][-2]["payload"]
        self.assertFalse(layout["legend"])
        self.assertLess(layout["page_width"], layout["page_height"])
        self.assertEqual(layout["extent_layer_name"], "Area")

    def reply(self, action, payload, _expected_identity):
        self.calls.append(action)
        source = str(self.root / "data" / ".." / "data" / "test.aprx") if self.args["project_mode"] == "copy" else None
        aprx = str(self.output / "test.aprx")
        project = source if not Path(aprx).exists() else aprx
        identity = ("real-session", project)
        if action != "status":
            self.assertEqual(_expected_identity, identity)
        if action == "status":
            return self.server._accept_live_result(action, {
                "bridge_session_id": identity[0], "project_path": source, "ok": True,
                "result": {"available": bool(source), "project": source, "protocol_version": VERSION}})
        self.server._request_local.reply_identity = identity
        if action == "project_inventory":
            return {"path": project, "is_dirty": False, "has_edits": False,
                    "maps": [{"name": "Study", "layer_count": 3}] if project == aprx else [],
                    "layouts": [{"name": "Sheet", "element_count": 4}] if project == aprx else []}
        if action in {"save_project_as", "create_blank_project"}:
            Path(aprx).write_bytes(b"editable")
            self.server._request_local.reply_identity = (identity[0], aprx)
            return {"success": True, "path_verified": True, "output_aprx": aprx}
        if action == "execute_batch":
            self.assertFalse(payload["continue_on_error"])
            steps = [{"index": i, "ok": True, "action": c["action"]}
                     for i, c in enumerate(payload["commands"], 1)]
            steps[-1]["result"] = {"layout": "Sheet", "valid": True, "issues": [], "error_count": 0,
                "surrounds": [{"surround_type": "legend", "legend_items": 1, "name": "Legend",
                               "x": 25.53, "y": 1.87, "width": 3.25, "height": 1.94},
                              {"surround_type": "north_arrow"},
                              {"surround_type": "scale_bar", "name": "Scale", "x": 11.35,
                               "y": 0.34, "width": 7.0, "height": 0.75}]}
            (self.output / "shade.tif").write_bytes(b"synthetic")
            return {"ok": True, "results": steps, "succeeded": len(steps)}
        if action == "save_project":
            return {"success": True, "project": aprx}
        self.assertEqual(action, "export_layout")
        file = Path(payload["output_file"])
        file.write_bytes(b"%PDF-" if file.suffix == ".pdf" else b"\x89PNG\r\n\x1a\n")
        return {"layout": "Sheet", "output": str(file)}

    def execute(self, change=lambda action, response: None):
        def invoke(action, payload, **kwargs):
            response = self.reply(action, payload, **kwargs)
            change(action, response)
            return response
        self.server._run_live = invoke
        self.cancel = threading.Event()
        self.server.jobs.start("build", 1, "live_build_map", self.cancel)
        return self.server.execute_tool("live_build_map", self.args, self.cancel, "build")

    def test_single_batch_and_fresh_output_only(self):
        result = self.execute()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.calls.count("execute_batch"), 1)
        self.assertEqual(len(result["outputs"]), 4)
        self.assertEqual(self.server.jobs.status("build")["status"], "completed")
        self.assertEqual(self.raster.read_bytes(), b"source")

    def test_align_native_anchor_and_check_before_export(self):
        def change(action, response):
            if action == "execute_batch" and self.calls.count("execute_batch") == 1:
                surrounds = response["results"][-1]["result"]["surrounds"]
                surrounds[0].update(x=24.35, y=4.36)
                surrounds[2].update(x=11.75)
                layout = self.plan_layout
                edits = _alignment({"surrounds": surrounds}, layout, "bottom_right")
                self.assertEqual(len(edits), 2)
                self.assertAlmostEqual(edits[0]["payload"]["y"], 3.81)
                self.assertAlmostEqual(edits[0]["payload"]["x"], 25.53)
                self.assertAlmostEqual(edits[1]["payload"]["x"], 11.35)
                self.assertAlmostEqual(_alignment({"surrounds": surrounds}, layout, "bottom_left")[0]["payload"]["x"], 0.92)
        self.plan_layout = self.plan()["build"][-2]["payload"]
        result = self.execute(change)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.calls.count("execute_batch"), 2)
        self.assertIn("align_and_recheck", result["phase_ms"])
        self.assertEqual(result["aligned_elements"], ["Legend", "Scale"])

    def test_unsuccessful_alignment_blocks_pdf(self):
        def change(action, response):
            if action == "execute_batch":
                response["results"][-1]["result"]["surrounds"][0].update(y=4.36)
        result = self.execute(change)
        self.assertFalse(result["ok"])
        self.assertIn("alignment_unconfirmed", result["quality"]["export_blockers"])
        self.assertNotIn("output_pdf", result["outputs"])

    def test_copy_switch_and_concurrent_status(self):
        self.args["project_mode"] = "copy"
        def change(action, response):
            self.server._live_project_path = "a-different-request"
        result = self.execute(change)
        self.assertTrue(result["ok"], result)

    def test_copy_rejects_a_different_project_before_save_as(self):
        self.args["project_mode"] = "copy"
        def change(action, response):
            if action == "project_inventory":
                response["path"] = str(self.root / "data" / "other.aprx")
        result = self.execute(change)
        self.assertEqual(result["failed_stage"], "inspect_source")
        self.assertNotIn("save_project_as", self.calls)

    def test_failed_save_as_never_reaches_build(self):
        self.args["project_mode"] = "copy"
        def change(action, response):
            if action == "save_project_as":
                response["success"] = False
        result = self.execute(change)
        self.assertFalse(result["ok"])
        self.assertNotIn("execute_batch", self.calls)

    def test_dirty_source_is_preserved(self):
        self.args["project_mode"] = "copy"
        result = self.execute(lambda a, r: r.update(is_dirty=True) if a == "project_inventory" else None)
        self.assertFalse(result["ok"])
        self.assertNotIn("save_project_as", self.calls)
        self.assertFalse(self.output.exists())

    def test_reject_open_project_in_blank_mode(self):
        result = self.execute(lambda a, r: r.update(available=True) if a == "status" else None)
        self.assertFalse(result["ok"])
        self.assertEqual(self.calls, ["status"])

    def test_incomplete_batch_does_not_save_or_export(self):
        def change(action, response):
            if action == "execute_batch":
                response["results"] = response["results"][:3]
                response["results"][-1].update(ok=False, error="failed")
        result = self.execute(change)
        self.assertIn("build[3]", result["failed_stage"])
        self.assertNotIn("save_project", self.calls)
        self.assertNotIn("export_layout", self.calls)

    def test_quality_gate_retains_preview_and_marks_job_failed(self):
        def change(action, response):
            if action == "execute_batch":
                quality = response["results"][-1]["result"]
                quality.update(issues=[{"kind": "overlap"}])
                quality["surrounds"][0]["legend_items"] = 0
        result = self.execute(change)
        self.assertTrue(_incomplete_plan("live_build_map", result))
        self.assertEqual(self.server.jobs.status("build")["status"], "failed")
        self.assertEqual(result["quality"]["export_blockers"], ["legend_item_count", "surround_collision"])
        self.assertTrue((self.output / "check.png").exists())
        self.assertFalse((self.output / "demo.pdf").exists())

    def test_cancellation(self):
        def change(action, response):
            if action == "execute_batch":
                self.cancel.set()
        with self.assertRaises(RequestCancelled):
            self.execute(change)
        self.assertEqual(self.server.jobs.status("build")["status"], "cancelled")
        self.assertNotIn("save_project", self.calls)


if __name__ == "__main__":
    unittest.main()
