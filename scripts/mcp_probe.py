from __future__ import annotations

import argparse
import base64
from collections import deque
import hmac
import http.client
import json
import math
from pathlib import Path
import queue
import re
import statistics
import subprocess
import sys
import threading
import time


SUPPORTED_PROTOCOL_VERSIONS = {
    "2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25",
}
PREFERRED_PROTOCOL_VERSION = "2025-11-25"


class ProbeClient:
    """Small sequential stdio client with a deadline for every request."""

    def __init__(self, command: list[str], timeout: float = 30.0):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Probe timeout must be a finite positive number")
        self.timeout = timeout
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._messages: queue.Queue[str | Exception | None] = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=8)
        self._next_id = 1
        self._threads = [
            threading.Thread(target=self._read_stdout, daemon=True),
            threading.Thread(target=self._read_stderr, daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _read_stdout(self) -> None:
        try:
            assert self.process.stdout is not None
            for line in self.process.stdout:
                self._messages.put(line)
        except Exception as error:
            self._messages.put(error)
        finally:
            self._messages.put(None)

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        try:
            # Fixed-size reads also drain errors that have no line breaks.
            while chunk := self.process.stderr.read(1024):
                self._stderr.append(chunk)
        except (OSError, ValueError):
            pass

    def _write(self, message: dict) -> None:
        if self.process.stdin is None:
            raise RuntimeError("MCP probe input pipe is unavailable")
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def notify(self, method: str, params: dict | None = None) -> None:
        message: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._write(message)

    def request(self, method: str, params: dict | None = None) -> dict:
        request_id = self._next_id
        self._next_id += 1
        deadline = time.monotonic() + self.timeout
        self._write({
            "jsonrpc": "2.0", "id": request_id, "method": method,
            "params": params or {},
        })
        while True:
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise queue.Empty
                item = self._messages.get(timeout=remaining)
            except queue.Empty:
                try:
                    self.notify("notifications/cancelled", {
                        "requestId": request_id, "reason": "Probe request timed out",
                    })
                except (OSError, ValueError):
                    pass
                raise TimeoutError(
                    f"MCP {method} timed out after {self.timeout:g} seconds"
                ) from None
            if item is None:
                # stdout may close just before the stderr reader finishes.
                self._threads[1].join(timeout=1)
                detail = "".join(self._stderr).strip()[-2000:]
                raise RuntimeError(f"MCP server stopped during {method}: {detail}")
            if isinstance(item, Exception):
                raise RuntimeError(f"MCP output could not be read: {item}") from item
            try:
                response = json.loads(item)
            except (TypeError, ValueError) as error:
                raise RuntimeError("MCP server returned invalid JSON") from error
            if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
                raise RuntimeError("MCP server returned an invalid JSON-RPC message")
            if "method" in response:
                if "id" in response:
                    reply = {"jsonrpc": "2.0", "id": response["id"]}
                    if response["method"] == "ping":
                        reply["result"] = {}
                    else:
                        reply["error"] = {
                            "code": -32601,
                            "message": "Probe client does not support this method",
                        }
                    self._write(reply)
                # Progress/log notifications are not the response to our request.
                continue
            if response.get("id") != request_id:
                raise RuntimeError(f"MCP response ID does not match {method}")
            if "error" in response:
                raise RuntimeError(f"MCP {method} failed: {response['error']}")
            result = response.get("result")
            if not isinstance(result, dict):
                raise RuntimeError(f"MCP {method} returned an invalid result")
            if result.get("isError") is True:
                raise RuntimeError(f"MCP {method} returned isError=true")
            return result

    def close(self) -> None:
        if self.process.stdin:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        for thread in self._threads:
            thread.join(timeout=1)
        for stream in (self.process.stdout, self.process.stderr):
            if stream:
                stream.close()


class PluginClient:
    """No proxies or redirects. Never include headers in diagnostics."""
    def __init__(self, config: Path, timeout: float):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Probe timeout must be a finite positive number")
        settings = json.loads(config.read_text(encoding="utf-8"))
        self.port = int(settings["mcp_http_port"])
        if settings.get("mcp_transport") != "addin_http" or not 1025 <= self.port <= 65535:
            raise ValueError("Local Add-in HTTP transport is not configured")
        self.timeout = timeout
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        self._next_id = 1
        # Authenticate the listener before issuing a token. Never read a key
        # location supplied by the listener or pass the key on the command line.
        key = base64.b64decode((config.parent / "live-bridge.key").read_bytes().strip(), validate=True)
        if len(key) < 32:
            raise ValueError("Invalid bridge signing key")
        status, headers, _ = self._send("GET", None)
        nonce = headers.get("X-ArcGIS-Nonce", "")
        proof = headers.get("X-ArcGIS-Proof", "")
        if status != 401 or not re.fullmatch("[0-9A-F]{64}", nonce):
            raise RuntimeError("Missing local ArcGIS Pro host challenge")
        mac = lambda value: hmac.digest(key, value.encode("ascii"), "sha256").hex()
        if not hmac.compare_digest(proof, mac(f"arcgis-pro-mcp/host/v1/{self.port}/{nonce}")):
            raise RuntimeError("ArcGIS Pro host verification failed")
        self.headers["Authorization"] = "Bearer " + mac("arcgis-pro-mcp/loopback/v1/" + nonce)

    def _send(self, verb: str, msg: dict | None) -> tuple:
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            body = json.dumps(msg, ensure_ascii=True) if msg is not None else None
            client.request(verb, "/mcp/", body, headers=self.headers)
            reply = client.getresponse()
            return reply.status, reply.headers, reply.read()
        finally:
            client.close()

    def notify(self, method: str, params: dict | None = None) -> None:
        status, _, _ = self._send("POST", {"jsonrpc": "2.0", "method": method, "params": params or {}})
        if status != 202:
            raise RuntimeError(f"Add-in notification failed: HTTP {status}")

    def request(self, method: str, params: dict | None = None) -> dict:
        request_id = self._next_id
        self._next_id += 1
        msg = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        status, headers, body = self._send("POST", msg)
        if status != 200:
            raise RuntimeError(f"Add-in {method} failed: HTTP {status}")
        reply = json.loads(body)
        if reply.get("jsonrpc") != "2.0" or reply.get("id") != request_id or "error" in reply:
            raise RuntimeError(f"Invalid Add-in response to {method}")
        result = reply["result"]
        if result.get("isError"):
            raise RuntimeError(f"Add-in {method} returned isError=true")
        if method == "initialize":
            session_id = headers.get("Mcp-Session-Id")
            if not session_id:
                raise RuntimeError("Missing MCP session ID")
            self.headers.update({"Mcp-Session-Id": session_id, "MCP-Protocol-Version": result["protocolVersion"]})
        return result

    def close(self) -> None:
        if "Mcp-Session-Id" in self.headers:
            self._send("DELETE", None)
            self.headers.pop("Mcp-Session-Id", None)


def probe(client: ProbeClient | PluginClient, with_arcpy: bool = False) -> dict:
    initialized = client.request("initialize", {
        "protocolVersion": PREFERRED_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "arcgis-bridge-probe", "version": "2"},
    })
    version = initialized.get("protocolVersion")
    if version not in SUPPORTED_PROTOCOL_VERSIONS:
        raise RuntimeError(f"Unsupported MCP protocol negotiated: {version}")
    capabilities = initialized.get("capabilities", {})
    if not isinstance(capabilities, dict) or "tools" not in capabilities:
        raise RuntimeError("MCP server did not advertise the tools capability")
    instructions = initialized.get("instructions", "")
    if "Do not call any tool for unrelated" not in instructions:
        raise RuntimeError("MCP server instructions are missing the unrelated-task exclusion")
    client.notify("notifications/initialized")

    tools: list[dict] = []
    params: dict = {}
    cursors: set[str] = set()
    for _ in range(100):
        listed = client.request("tools/list", params)
        page = listed.get("tools")
        if not isinstance(page, list) or any(not isinstance(tool, dict) for tool in page):
            raise RuntimeError("MCP tools/list returned an invalid tools array")
        tools.extend(page)
        cursor = listed.get("nextCursor")
        if cursor is None:
            break
        if not isinstance(cursor, str) or cursor in cursors:
            raise RuntimeError("MCP tools/list returned an invalid or repeated cursor")
        cursors.add(cursor)
        params = {"cursor": cursor}
    else:
        raise RuntimeError("MCP tools/list exceeded the probe page limit")
    names = {tool.get("name") for tool in tools}
    required = {"arcgis_status", "scan_data_folder", "describe_dataset", "live_bridge_status"}
    missing = sorted(required - names)
    if missing:
        raise RuntimeError(f"Required MCP tools are missing: {missing}")

    summary: dict[str, object] = {
        "server": initialized.get("serverInfo"),
        "protocolVersion": version,
        "instructions": True,
        "toolCount": len(tools),
    }
    if isinstance(client, PluginClient):
        live = client.request("tools/call", {"name": "arcgis_status", "arguments": {"mode": "live"}})
        data = json.loads(live["content"][0]["text"])
        if data.get("transport") != "addin_http" or data.get("protocol_version") != summary["server"]["version"]:
            raise RuntimeError("MCP is not connected to a matching live Add-in")
        summary["live"] = "addin_http"
    if with_arcpy:
        client.request("tools/call", {"name": "arcgis_status", "arguments": {"mode": "arcpy"}})
        summary["arcpy"] = "ok"
    return summary


def benchmark(client: ProbeClient | PluginClient, samples: int) -> dict:
    """Compare the same compact status read, alone and as an ordered batch."""
    if not 1 <= samples <= 100:
        raise ValueError("Benchmark requires 1–100 samples")

    def measure(name: str, arguments: dict) -> tuple[dict, float]:
        start = time.perf_counter()
        reply = client.request("tools/call", {"name": name, "arguments": arguments})
        elapsed = (time.perf_counter() - start) * 1000
        return json.loads(reply["content"][0]["text"]), elapsed

    # Warm the session, bind the live identity and require a matching Add-in.
    status, _ = measure("arcgis_status", {"mode": "live"})
    times = [measure("arcgis_status", {"mode": "live"})[1] for _ in range(samples)]
    batch, elapsed = measure("live_execute_batch", {
        "commands": [{"action": "status", "payload": {"compact": True}} for _ in range(samples)],
        "compact": True,
    })
    if not batch.get("ok") or batch.get("succeeded") != samples:
        raise RuntimeError("Incomplete read-only status batch")
    return {
        "transport": status["transport"], "samples": samples,
        "median_ms": round(statistics.median(times), 3),
        "p95_ms": round(sorted(times)[math.ceil(len(times) * 0.95) - 1], 3),
        "sequential_ms": round(sum(times), 3), "batch_ms": round(elapsed, 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe an installed ArcGIS Pro MCP server")
    parser.add_argument("--python")
    parser.add_argument("--server", type=Path)
    parser.add_argument("--addin-http", action="store_true")
    parser.add_argument("--auth-headers", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--with-arcpy", action="store_true")
    parser.add_argument("--benchmark", type=int, default=0, help="Compare 1–100 live status reads with a single batch")
    parser.add_argument("--timeout", type=float, default=None,
                        help="Per-request deadline in seconds (default: 30; 120 with --with-arcpy)")
    args = parser.parse_args()
    timeout = args.timeout if args.timeout is not None else (120.0 if args.with_arcpy else 30.0)
    if args.auth_headers:
        if sys.stdout.isatty():
            parser.error("Credential helper must be invoked by the MCP client")
        private = PluginClient(args.config, 3)
        print(json.dumps({"Authorization": private.headers["Authorization"]}))
        return 0
    if args.addin_http:
        client = PluginClient(args.config, timeout)
    elif args.python and args.server:
        client = ProbeClient([args.python, str(args.server), "--config", str(args.config)], timeout)
    else:
        parser.error("Pass --addin-http or --python and --server")
    try:
        summary = probe(client, args.with_arcpy)
        if args.benchmark:
            summary["benchmark"] = benchmark(client, args.benchmark)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
