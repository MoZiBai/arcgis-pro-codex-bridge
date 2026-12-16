"""Private, bidirectional stdio channel owned by the ArcGIS Pro Add-in.

Only the child reader can interpret host frames. An ordinary MCP message,
including one received over HTTP, cannot inject a live reply or cancellation.
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time
from typing import Callable


class HostPipe:
    def __init__(self, emit: Callable) -> None:
        self._emit = emit
        self._pending: dict[str, queue.Queue] = {}
        self._lock = threading.Lock()
        self._closed = False

    def requests(self):
        try:
            for raw in sys.stdin.buffer:
                frame = json.loads(raw)
                if frame["kind"] == "request":
                    yield json.dumps(frame["message"], ensure_ascii=True).encode("ascii")
                elif frame["kind"] == "reply":
                    with self._lock:
                        target = self._pending.pop(frame["id"], None)
                    if target is not None:
                        target.put(frame["envelope"])
                else:
                    raise ValueError("Invalid host pipe frame")
        finally:
            with self._lock:
                self._closed = True
                for pending in self._pending.values():
                    pending.put(None)
                self._pending.clear()

    def exchange(self, job_id: str, envelope: str, timeout: float, check_cancelled: Callable) -> str:
        replies: queue.Queue = queue.Queue()
        with self._lock:
            if self._closed:
                raise ConnectionError("ArcGIS Pro host disconnected")
            self._pending[job_id] = replies
        try:
            deadline = time.monotonic() + timeout
            self._emit({"kind": "sdk", "id": job_id, "envelope": envelope})
            while True:
                check_cancelled()
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("SDK deadline reached; check project state before retrying")
                try:
                    result = replies.get(timeout=min(0.05, left))
                except queue.Empty:
                    continue
                if result is None:
                    raise ConnectionError("ArcGIS Pro host disconnected during execution")
                return result
        except BaseException:
            if not self._closed:
                self._emit({"kind": "cancel", "id": job_id})
            raise
        finally:
            with self._lock:
                self._pending.pop(job_id, None)
