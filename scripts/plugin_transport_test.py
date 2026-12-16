"""Integration test: real Add-in transport + Python runtime; no Esri SDK or real data."""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

from mcp_probe import PluginClient, ProbeClient, benchmark, probe


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.arcgis_mcp.server import VERSION, TOOLS, _encode_signed_queue_envelope, _decode_signed_queue_envelope


def setup(root: Path, port: int) -> Path:
    for name in ("data", "config", "runtime", "tools"):
        (root / name).mkdir()
    shutil.copyfile(ROOT / "scripts" / "mcp_probe.py", root / "tools" / "mcp_probe.py")
    for source in (ROOT / "src" / "arcgis_mcp").glob("*.py"):
        shutil.copyfile(source, root / "runtime" / source.name)
    (root / "data" / "demo.tif").touch()
    (root / "config" / "live-bridge.key").write_bytes(base64.b64encode(os.urandom(32)))
    path = root / "config" / "config.json"
    path.write_text(json.dumps({
        "mcp_http_port": port, "mcp_transport": "addin_http", "arcgis_python": sys.executable,
        "mcp_python": sys.executable,
        "allowed_data_roots": [str(root / "data")], "output_root": str(root / "out"),
        "live_bridge_queue": str(root / "queue"), "live_bridge_timeout_seconds": 5,
        "live_arcpy_worker_fallback": False,
    }), encoding="utf-8")
    return path


def check_registration(root: Path, client: PluginClient) -> None:
    if os.name != "nt":
        return
    # Generate the registration with the real installer, in a private test
    # directory only. No output from the credential helper is written to logs.
    env = dict(os.environ, TEST_BRIDGE_ROOT=str(root), TEST_BRIDGE_PYTHON=sys.executable,
               TEST_BRIDGE_PORT=str(client.port))
    script = r"""
    $ErrorActionPreference = 'Stop'
    Import-Module ./scripts/ArcGISBridge.Installation.psm1
    $root = $env:TEST_BRIDGE_ROOT
    $argsForTest = @{
        CodexHome = (Join-Path $root 'client')
        Command = $env:TEST_BRIDGE_PYTHON
        Server = (Join-Path $root 'runtime\server.py')
        Config = (Join-Path $root 'config\config.json')
        WorkingDirectory = $root
        HttpPort = [int]$env:TEST_BRIDGE_PORT
    }
    Set-ArcGISBridgeGlobalMcpRegistration @argsForTest | Out-Null
    """
    subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", script],
                   cwd=ROOT, check=True, env=env, timeout=20)
    toml = (root / "client" / "config.toml").read_text(encoding="utf-8")
    helper = json.loads(re.search(r"(?m)^http_headers_helper = (.+)$", toml).group(1))
    assert "Bearer " not in toml and "live-bridge.key" not in toml
    output = subprocess.check_output(helper, timeout=15)
    if json.loads(output) != {"Authorization": client.headers["Authorization"]}:
        raise AssertionError("Registered credential helper failed")


def call(client: PluginClient | ProbeClient, tool: str, arguments: dict | None = None) -> dict:
    result = client.request("tools/call", {"name": tool, "arguments": arguments or {}})
    return json.loads(result["content"][0]["text"])


def exercise_queue(root: Path, config: Path, direct: PluginClient) -> None:
    client = ProbeClient([sys.executable, str(root / "runtime" / "server.py"), "--config", str(config)], 10)
    try:
        assert probe(client)["toolCount"] == len(TOOLS)
        times = benchmark(client, 20)
        assert times["transport"] == "signed_queue"
        print(f"mocked SDK / signed queue status: {times}")
        assert call(client, "arcgis_status", {"mode": "live"})["http_host"] == "enabled"
        assert call(direct, "live_create_map", {"map_name": "change-project"})["count"] == 3
        try:
            call(client, "live_create_map", {"map_name": "stale"})
        except RuntimeError as exc:
            assert "isError=true" in str(exc)
        else:
            raise AssertionError("Queue request executed on a different project")
        assert call(client, "arcgis_status", {"mode": "live"})["project_loaded"]
        assert call(client, "live_create_map", {"map_name": "fresh"})["count"] == 4
        for connection in (direct, client):
            result = call(connection, "live_execute_batch", {"compact": True, "commands": [
                {"action": "run_geoprocessing", "payload": {"tool": "analysis.Buffer", "kwargs": {
                    "in_features": "Test", "out_feature_class": str(root / "out" / "test.shp"),
                    "buffer_distance_or_field": "50 Meters"}, "add_outputs_to_map": False}},
                {"action": "add_data", "payload": {"data_paths": [str(root / "out" / "test.shp")]}},
                {"action": "apply_symbology", "layer_from_step": 2, "payload": {"preset": "buffer"}},
            ]})
            assert result["succeeded"] == 3 and result["results"][0]["result"] is None
            assert result["results"][-1]["result"]["layer_name"] == "新图层"
    finally:
        client.close()

    key = base64.b64decode((root / "config" / "live-bridge.key").read_bytes())
    def job(action="status", **extra):
        return dict(id=uuid.uuid4().hex, idempotency_key=uuid.uuid4().hex, action=action,
                    payload={"map_name": "fixture"}, expires_at=time.time() + 10) | extra

    def submit(message, *, tamper=False):
        id_ = message["id"]
        jobs = root / "queue" / "jobs"
        temp = jobs / (id_ + ".tmp")
        envelope = _encode_signed_queue_envelope(message, key)
        if tamper:
            envelope = envelope.replace("fixture", "modified")
        temp.write_text(envelope, encoding="ascii")
        temp.replace(jobs / (id_ + ".json"))
        path = root / "queue" / "results" / (id_ + ".json")
        deadline = time.monotonic() + 5
        while not path.exists():
            if time.monotonic() > deadline:
                raise TimeoutError("No signed queue result")
            time.sleep(0.01)
        reply = _decode_signed_queue_envelope(path.read_text(encoding="utf-8"), key)
        path.unlink()
        assert reply["id"] == id_
        return reply

    assert not submit(job(), tamper=True)["ok"]
    assert submit(job(expires_at=time.time() - 10))["type"] == "TimeoutException"
    status = submit(job())
    binding = {"expected_session_id": status["bridge_session_id"], "expected_project_path": status["project_path"]}
    assert not submit(job("create_map", **(binding | {"expected_session_id": "expired"})))["ok"]
    cancelled = job("create_map", **binding)
    marker = root / "queue" / "cancellations" / (cancelled["id"] + ".json")
    marker.write_text(_encode_signed_queue_envelope({"id": cancelled["id"]}, key), encoding="ascii")
    assert not submit(cancelled)["ok"]
    once = job("create_map", **binding)
    assert submit(once)["result"]["count"] == 5
    assert submit(once)["result"]["count"] == 5
    assert call(direct, "live_create_map", {"map_name": "final"})["count"] == 6
    print("queue ok: project and session changes, expiry, tampering, cancellation, deduplication")


def exercise(root: Path, config: Path) -> None:
    first, second = PluginClient(config, 10), PluginClient(config, 10)
    check_registration(root, first)
    assert first._send("GET", None)[0] == 405
    first.headers["Origin"] = "https://invalid.example"
    assert first._send("GET", None)[0] == 403
    del first.headers["Origin"]
    assert first._send("POST", {"jsonrpc": "2.0", "id": 4, "method": "ping"})[0] == 400
    start = time.perf_counter()
    summary = probe(first)
    assert summary["toolCount"] == len(TOOLS) and summary["live"] == "addin_http"
    print(f"handshake + {len(TOOLS)} tools + signed status: {1000 * (time.perf_counter() - start):.1f} ms")
    assert probe(second) == summary
    assert first.headers["Mcp-Session-Id"] != second.headers["Mcp-Session-Id"]
    sample = {"jsonrpc": "2.0", "id": "中文", "method": "tools/call",
              "params": {"name": "live_create_map", "arguments": {"map_name": "示例"}}}
    status, _, body = first._send("POST", sample)
    assert status == 200 and json.loads(body)["id"] == "中文"
    assert first._send("POST", sample)[0] == 400
    assert call(first, "live_create_map", {"map_name": "second"})["count"] == 2
    first.headers["MCP-Protocol-Version"] = "2099-01-01"
    assert first._send("POST", sample)[0] == 400
    first.headers["MCP-Protocol-Version"] = summary["protocolVersion"]
    cli_helper = subprocess.check_output([
        sys.executable, str(ROOT / "scripts" / "mcp_probe.py"), "--config", str(config), "--auth-headers",
    ], timeout=10)
    assert json.loads(cli_helper) == {"Authorization": first.headers["Authorization"]}
    samples = benchmark(first, 20)
    assert samples["transport"] == "addin_http" and samples["samples"] == 20
    assert samples["p95_ms"] >= samples["median_ms"] and samples["batch_ms"] > 0
    print(f"mocked SDK / signed HTTP status: {samples}")
    for name, arguments in [
        ("live_execute_batch", {"commands": [{"action": "run_geoprocessing", "payload": {"tool": "management.Delete"}}]}),
        ("live_export_layout", {"layout_name": "test", "output_file": str(root / "data" / "out.pdf")}),
    ]:
        try:
            call(first, name, arguments)
        except RuntimeError as exc:
            assert "isError=true" in str(exc)
        else:
            raise AssertionError(f"Action should have failed: {name}")
    batch = call(first, "live_execute_batch", {"commands": [
        {"action": "add_data", "payload": {"data_paths": [str(root / "data" / "demo.tif")]}},
        {"action": "manage_layers", "layer_from_step": 1, "payload": {"name": "示例"}},
    ]})
    assert batch["succeeded"] == 2 and batch["results"][1]["result"]["layer_names"] == ["新图层"]
    future_output = str(root / "out" / "buffer.shp")
    for keep_going in (True, False):
        batch_msg = {"jsonrpc": "2.0", "id": "partial-" + str(keep_going), "method": "tools/call",
                     "params": {"name": "live_execute_batch", "arguments": {
                         "continue_on_error": keep_going, "commands": [
                             {"action": "run_geoprocessing", "payload": {"tool": "analysis.Buffer",
                                 "kwargs": {"in_features": "test", "out_feature_class": future_output,
                                            "buffer_distance_or_field": "failure"}}},
                             {"action": "add_data", "payload": {"data_paths": [future_output]}},
                             {"action": "zoom_to_layer", "layer_from_step": 2},
                             {"action": "capabilities"},
                         ]}}}
        status, _, body = first._send("POST", batch_msg)
        result = json.loads(body)["result"]
        assert status == 200 and result["isError"] and result["structuredContent"]["status"] == "failed"
        partial = json.loads(result["content"][0]["text"])["results"]
        assert len(partial) == (4 if keep_going else 1) and partial[0]["ok"] is False
        if keep_going:
            assert partial[1]["skipped"] and partial[2]["skipped"] and partial[3]["ok"]
        job = call(first, "arcgis_job_status", {"job_id": batch_msg["id"]})
        assert job["status"] == "failed"
        assert job["timings_ms"]["live_roundtrip"] >= job["timings_ms"]["sdk_dispatch"] >= 0
    terrain = call(first, "live_create_terrain_stack", {
        "dem_layer_name": "DEM", "hillshade_output": str(root / "out" / "hill.tif"),
        "minimum": 0, "maximum": 1500, "color_stops": ["#000000", "#ffffff"],
    })
    assert terrain["order"]["position"] == "top" and terrain["order"]["layer_name"] == "DEM 山体阴影"
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        slow_id = first._next_id
        slow = executor.submit(call, first, "live_describe_layer", {"layer_name": "slow"})
        time.sleep(0.15)
        second._next_id = slow_id
        queued = executor.submit(call, second, "arcgis_status", {"mode": "live"})
        time.sleep(0.05)
        assert not queued.done(), "SDK dispatch was not serialized"
        first.notify("notifications/cancelled", {"requestId": slow_id})
        assert queued.result(timeout=3)["transport"] == "addin_http"
        try:
            slow.result(timeout=2)
        except RuntimeError as exc:
            assert "Invalid Add-in response" in str(exc)
        else:
            raise AssertionError("Expected cancellation")
    assert call(first, "arcgis_status")["available"]
    assert all(not list(folder.glob("*.json")) for folder in (root / "queue").iterdir())
    exercise_queue(root, config, first)
    old = first.headers["Mcp-Session-Id"]
    first.close()
    first.headers["Mcp-Session-Id"] = old
    assert first._send("GET", None)[0] == 404
    second.close()
    print("transport ok: authentication, tools, policy, batch, shared SDK gate, cancellation, both routes")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dotnet", default="dotnet")
    args = parser.parse_args()
    dll = ROOT / "addin" / "TransportTests" / "bin" / "Release" / "net8.0" / "TransportTests.dll"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="MCP 测试 'transport' ") as name:
        root = Path(name)
        config = setup(root, port)
        host = subprocess.Popen(
            [args.dotnet, str(dll), str(root), VERSION],
            text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        try:
            if host.stdout.readline().strip() != "ready":
                raise RuntimeError("Transport test host failed to start")
            exercise(root, config)
        finally:
            try:
                host.communicate("\n", timeout=12)
            except subprocess.TimeoutExpired:
                host.kill()
                host.wait()
                raise
        assert host.returncode == 0


if __name__ == "__main__":
    main()
