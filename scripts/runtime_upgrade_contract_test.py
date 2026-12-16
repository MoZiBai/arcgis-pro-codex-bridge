"""Exercise reader isolation, GP signatures and batch planning without ArcGIS."""
from __future__ import annotations

import concurrent.futures
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock

from arcpy_worker_fallback_contract_test import make_server
from src.arcgis_mcp.server import VERSION
from src.arcgis_mcp.warm_worker import REUSABLE_ACTIONS


FAKE_ARCPY = """
import os, sys
from types import SimpleNamespace
from src.arcgis_mcp.worker import main
state = {"resets": 0, "cleared": 0}
def status():
    print("unstructured ArcPy log")
    return {"Version": "3.6", "BuildNumber": os.getpid(), "LicenseLevel": state["resets"],
            "LicenseType": state["cleared"]}
def reset():
    state["resets"] += 1
def clear():
    state["cleared"] += 1
def walk(folder, **kwargs):
    if folder == "error":
        raise ValueError("synthetic error")
    return []
sys.modules["arcpy"] = SimpleNamespace(GetInstallInfo=status, ProductInfo=lambda: "test",
    ResetEnvironments=reset, management=SimpleNamespace(ClearWorkspaceCache=clear),
    da=SimpleNamespace(Walk=walk))
raise SystemExit(main())
"""


def gp_schema():
    return {"tool": "analysis.Buffer", "parameters": [
        {"name": name, "direction": direction, "parameter_type": kind}
        for name, direction, kind in [
            ("in_features", "Input", "Required"),
            ("out_feature_class", "Output", "Required"),
            ("distance", "Input", "Required"),
            ("side", "Input", "Optional"),
            ("units", "Input", "Optional"),
            ("derived", "Output", "Derived"),
        ]
    ]}


class RuntimeUpgrade(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.server = make_server(self.root)
        self.addCleanup(self.server.close)
        self.server._worker_command = lambda: [sys.executable, "-c", FAKE_ARCPY]
        self.output = str(self.root / "output" / "new.shp")
        self.source = str(self.root / "data" / "source.shp")
        Path(self.source).touch()

    def test_reuse_cleanup_error_and_retirement(self):
        worker = self.server._run_worker
        first = worker("status", {})["install"]
        self.assertEqual(first["LicenseLevel"], 0)
        worker("scan", {"folder": "synthetic"})
        second = worker("status", {})["install"]
        self.assertEqual(first["BuildNumber"], second["BuildNumber"])
        self.assertEqual(second["LicenseLevel"], 2)
        self.assertEqual(second["LicenseType"], 1)
        with self.assertRaisesRegex(RuntimeError, "synthetic error"):
            worker("scan", {"folder": "error"})
        self.assertIsNone(self.server._reader._process)
        self.assertEqual(worker("status", {})["install"]["LicenseLevel"], 0)
        self.assertFalse({"run_gp", "add_data", "export_layout", "create_project_from_template"} & REUSABLE_ACTIONS)
        self.server.close()
        self.assertIsNone(self.server._reader._process)

    def test_idle_and_queued_timeout(self):
        self.server._reader._idle = 0.1
        self.server._run_worker("status", {})
        process = self.server._reader._process
        process.wait(timeout=4)
        self.assertEqual(process.returncode, 0)
        self.server.timeout = 0.05
        with self.server._reader._lock, self.assertRaises(TimeoutError):
            self.server._run_worker("status", {})

    def test_job_timings_distinguish_reader_reuse(self):
        for job_id in ("reader_cold", "reader_warm", "worker_oneshot"):
            if job_id == "worker_oneshot":
                self.server.close()
                self.server._reader = None
            cancel = threading.Event()
            self.server.jobs.start(job_id, job_id, "arcgis_status", cancel)
            self.server.execute_tool("arcgis_status", {"mode": "arcpy"}, cancel, job_id)
            timings = self.server.jobs.status(job_id)["timings_ms"]
            self.assertEqual(set(timings), {job_id, "arcpy_import", "arcpy_action"})
            self.assertGreater(timings[job_id], 0)

    def test_concurrent_readers_and_one_shot(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            replies = list(pool.map(lambda _: self.server._run_worker("status", {})["install"], range(10)))
        self.assertEqual(len({r["BuildNumber"] for r in replies}), 1)
        self.assertEqual(sorted(r["LicenseLevel"] for r in replies), list(range(10)))
        self.server.close()
        self.server._reader = None
        one = self.server._run_worker("status", {})
        self.assertEqual(one["install"]["LicenseLevel"], 0)

    def test_catalog_and_named_parameters(self):
        self.server._run_worker = Mock(side_effect=lambda *_: gp_schema())
        info = self.server.call_tool("describe_arcgis_geoprocessing_tool", {"tool": "analysis.Buffer"})
        info["parameters"].clear()
        self.server._run_live = Mock(return_value={})
        self.server.call_tool("live_run_geoprocessing_tool", {
            "tool": "analysis.Buffer", "args": [self.source], "add_outputs_to_map": False,
            "kwargs": {"units": "meters", "out_feature_class": self.output, "DISTANCE": 50},
        })
        prepared = self.server._run_live.call_args.args[1]
        self.assertEqual(prepared["args"], [self.source, self.output, 50, None, "meters"])
        self.assertFalse(prepared["kwargs"])
        self.assertEqual(self.server._run_worker.call_count, 1)
        for name in ("invalid", "in_features", "derived"):
            with self.assertRaises(ValueError):
                self.server._prepare_gp({"tool": "analysis.Buffer", "args": [self.source, self.output, 1],
                                         "kwargs": {name: "unexpected"}})
        with self.assertRaises(PermissionError):
            self.server._prepare_gp({"tool": "analysis.Buffer", "args": [self.source, self.source, 1]})

    def test_future_dataset_only_from_a_matching_producer(self):
        self.server._run_worker = Mock(return_value=gp_schema())
        gp = {"action": "run_geoprocessing", "payload": {
            "tool": "analysis.Buffer", "args": [self.source, self.output, 50], "add_outputs_to_map": False}}
        load = {"action": "add_data", "payload": {"data_paths": [self.output]}}
        style = {"action": "apply_vector_symbology", "layer_from_step": 2}
        commands = self.server._prepare_batch([gp, load, style])
        self.server._run_worker.assert_not_called()
        self.assertEqual(commands[1]["depends_on"], [1])
        self.assertEqual(commands[2]["depends_on"], [2])
        with self.assertRaises(FileNotFoundError):
            self.server._prepare_batch([load, gp])
        with self.assertRaises(ValueError):
            self.server._prepare_batch([gp, load, dict(style, action="delete_features")])
        with self.assertRaises(ValueError):
            self.server._prepare_batch([gp, load, dict(style, depends_on=[4])])
        with self.assertRaises(PermissionError):
            self.server._prepare_batch([dict(gp, payload={"tool": "management.Delete"})])
        with self.assertRaises(ValueError):
            self.server._prepare_batch([{"action": "run_arcpy_worker"}])

    def test_status_does_not_start_arcpy_when_live(self):
        self.server._run_live = Mock(return_value={"available": False, "protocol_version": VERSION})
        self.server._run_worker = Mock(return_value={"python": "test"})
        status = self.server.call_tool("arcgis_status", {})
        self.assertFalse(status["project_loaded"])
        self.assertIsNone(status["background_arcpy_available"])
        self.server._run_worker.assert_not_called()
        self.server.call_tool("arcgis_status", {"mode": "arcpy"})
        self.server._run_worker.assert_called_once_with("status", {})

    def test_gp_multi_input_dependencies_and_output_protection(self):
        schema = {"parameters": [
            {"name": "inputs", "direction": "Input", "parameter_type": "Required"},
            {"name": "output", "direction": "Output", "parameter_type": "Required"},
        ]}
        self.server._run_worker = Mock(return_value=schema)
        create = {"action": "run_geoprocessing", "payload": {
            "tool": "management.CopyFeatures", "args": [self.source, self.output]}}
        second = str(Path(self.output).with_name("merged.shp"))
        for inputs in ([self.output, self.source], f"'{self.source}';'{self.output}'"):
            merge = {"action": "run_geoprocessing", "payload": {
                "tool": "management.Merge", "args": [inputs, second]}}
            self.assertEqual(self.server._prepare_batch([create, merge])[1]["depends_on"], [1])
            with self.assertRaises(PermissionError):
                self.server._prepare_gp({"tool": "management.Merge", "args": [inputs, self.output]})
        with self.assertRaises(PermissionError):
            self.server.call_tool("run_geoprocessing_tool", {
                "tool": "management.CopyFeatures", "args": [self.source, self.source]})
        with self.assertRaises(PermissionError):
            self.server._prepare_gp({"tool": "management.DeleteIdentical"})
        with self.assertRaises(PermissionError):
            self.server._prepare_gp({"tool": "management.Merge",
                "args": [f"{self.source};{self.root / 'outside.shp'}", second]})

    def test_legacy_plugin_rejected_before_batch(self):
        self.server._live_session_id = "old"
        self.server._live_protocol = "0.30.0"
        with self.assertRaisesRegex(RuntimeError, "matching Add-in"):
            self.server.call_tool("live_execute_batch", {"commands": [{"action": "status"}]})
        self.assertFalse(list((self.server.live_queue / "jobs").iterdir()))

    def test_terrain_requires_only_two_dispatches(self):
        self.server._run_live = Mock(side_effect=[
            {"map": "demo", "path": self.source},
            {"results": [{"ok": True, "result": {}}] * 6},
        ])
        self.server.call_tool("live_create_terrain_stack", {
            "hillshade_output": str(self.root / "output" / "demo.tif"), "dem_layer_name": "demo",
            "minimum": 0, "maximum": 1, "color_stops": ["#000000", "#ffffff"],
        })
        self.assertEqual([item.args[0] for item in self.server._run_live.call_args_list],
                         ["describe_layer", "execute_batch"])
        self.assertEqual(len(self.server._run_live.call_args.args[1]["commands"]), 6)


if __name__ == "__main__":
    unittest.main()
