"""A single, lazy ArcPy reader. Writes still use an isolated interpreter."""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
import uuid
from typing import Any, Callable


REUSABLE_ACTIONS = frozenset({
    "status", "search_gp_tools", "describe_gp_tool", "scan", "describe",
    "field_values", "project_info",
})


class WarmWorker:
    def __init__(self, terminate: Callable, idle: float = 300) -> None:
        self._terminate = terminate
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._idle = max(1, min(idle, 3600))
        self._timer: threading.Timer | None = None
        self._uses = 0

    def _stop(self, *, abort: bool = False) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None
        process, self._process = self._process, None
        if process is None:
            return
        if not abort:
            try:
                process.stdin.close()
                process.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if process.poll() is None:
            self._terminate(process)
        for stream in (process.stdin, process.stdout):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def close(self) -> None:
        with self._lock:
            self._stop()

    def _expire(self) -> None:
        with self._lock:
            if threading.current_thread() is self._timer:
                self._stop()

    @staticmethod
    def _exchange(process: subprocess.Popen[str], message: str, nonce: str, replies: queue.Queue) -> None:
        try:
            process.stdin.write(message + "\n")
            process.stdin.flush()
            for line in process.stdout:
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict) and value.get("request_id") == nonce:
                    replies.put(value)
                    return
            raise RuntimeError("ArcPy reader exited without a matching reply")
        except Exception as exc:
            replies.put(exc)

    def run(self, command: list[str], cwd: str, request: dict[str, Any], timeout: float,
            check_cancelled: Callable[[], None]) -> dict[str, Any]:
        if request["action"] not in REUSABLE_ACTIONS:
            raise ValueError("Only read operations can share the ArcPy reader")
        deadline = time.monotonic() + timeout

        def interval() -> float:
            check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"ArcPy reader exceeded the {timeout}-second timeout")
            return min(remaining, 0.05)

        while not self._lock.acquire(timeout=interval()):
            pass
        try:
            interval()
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if self._process is None or self._process.poll() is not None:
                self._stop()
                self._process = subprocess.Popen(
                    [*command, "--persistent"], cwd=cwd, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                    encoding="utf-8", errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self._uses = 0
            nonce = uuid.uuid4().hex
            message = json.dumps(dict(request, request_id=nonce), ensure_ascii=True)
            replies: queue.Queue = queue.Queue(maxsize=1)
            # Windows pipe writes can also block while ArcPy is importing.
            threading.Thread(target=self._exchange, daemon=True,
                             args=(self._process, message, nonce, replies)).start()
            while True:
                try:
                    reply = replies.get(timeout=interval())
                    break
                except queue.Empty:
                    continue
            if isinstance(reply, Exception):
                raise reply
            reply["reader_cold"] = self._uses == 0
            self._uses += 1
            if reply.get("retire") or not reply.get("ok") or self._uses >= 200:
                self._stop()
            else:
                self._timer = threading.Timer(self._idle, self._expire)
                self._timer.daemon = True
                self._timer.start()
            return reply
        except BaseException:
            self._stop(abort=True)
            raise
        finally:
            self._lock.release()
