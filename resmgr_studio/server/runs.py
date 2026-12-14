"""Run queue for the dashboard (spec §7, §8.2).

Runs execute one at a time on a single worker thread, in the order they were
requested. Each run keeps every event it produced, so any number of browsers can
follow it, and a browser that reconnects can resume from the last event it saw.
"""

from __future__ import annotations

import queue
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from resmgr_studio.handwritten import DriverSource
from resmgr_studio.pipeline import Pipeline, PipelineResult, new_run_id

MAX_RUNS_KEPT = 50


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class Run:
    run_id: str
    command: str
    spec_path: Path
    requested_at: str = field(default_factory=_now)
    status: str = "queued"  # queued, running, finished
    events: list[dict[str, Any]] = field(default_factory=list)
    result: PipelineResult | None = None
    name: str | None = None
    driver: DriverSource | None = None  # a hand-written driver, for `check` runs
    bugs: list[str] = field(default_factory=list)  # planted bugs switched on, for the fault lab
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add_event(self, event: dict[str, Any]) -> None:
        with self._lock:
            event = {"seq": len(self.events), **event}
            self.events.append(event)

    def events_since(self, index: int) -> list[dict[str, Any]]:
        with self._lock:
            return self.events[index:]

    @property
    def finished(self) -> bool:
        return self.status == "finished"

    def summary(self, position: int | None = None) -> dict[str, Any]:
        r = self.result
        report = r.report if r is not None else None
        out: dict[str, Any] = {
            "run_id": self.run_id,
            "command": self.command,
            "name": self.name or (r.name if r else None),
            "status": self.status,
            "requested_at": self.requested_at,
            "result": r.result if r else None,
            "exit_code": int(r.exit_code) if r else None,
            "duration_ms": r.duration_ms if r else None,
            "passed": report.passed_count if report else None,
            "total": len(report.checks) if report else None,
            "driver": "hand-written" if self.driver is not None else "generated",
            "bugs": self.bugs,
        }
        if position is not None:
            out["position"] = position
        return out


class RunManager:
    """Accepts run requests, queues them, and runs them one by one."""

    def __init__(self, pipeline_factory: Callable[..., Pipeline]) -> None:
        """`pipeline_factory(spec_path, command, run_id, listener, driver)` makes the pipeline for a run."""
        self._pipeline_factory = pipeline_factory
        self._runs: OrderedDict[str, Run] = OrderedDict()
        self._queue: queue.Queue[Run | None] = queue.Queue()
        self._order: list[str] = []  # queued run ids, in order
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._work, name="resmgr-runs", daemon=True)
            self._worker.start()

    def stop(self, timeout: float = 5.0) -> None:
        if self._worker is not None and self._worker.is_alive():
            self._queue.put(None)
            self._worker.join(timeout)

    # -- requests -------------------------------------------------------------

    def submit(self, spec_path: Path, command: str = "run", name: str | None = None,
               run_id: str | None = None, driver: DriverSource | None = None, bugs: list[str] | None = None) -> Run:
        run = Run(run_id=run_id or new_run_id(), command=command, spec_path=spec_path, name=name,
                  driver=driver, bugs=list(bugs or []))
        with self._lock:
            self._runs[run.run_id] = run
            self._order.append(run.run_id)
            position = len(self._order)
            self._prune()
        run.add_event({"run_id": run.run_id, "stage": "queue", "status": "queued", "ts": _now(),
                       "position": position,
                       "message": "next in line" if position == 1 else f"waiting behind {position - 1} other run(s)"})
        self._queue.put(run)
        return run

    def get(self, run_id: str) -> Run | None:
        with self._lock:
            return self._runs.get(run_id)

    def position(self, run_id: str) -> int | None:
        """1-based place in the queue, or None if the run is not waiting."""
        with self._lock:
            try:
                return self._order.index(run_id) + 1
            except ValueError:
                return None

    def recent(self, limit: int = 20) -> list[Run]:
        with self._lock:
            return list(reversed(self._runs.values()))[:limit]

    def busy(self) -> bool:
        with self._lock:
            return bool(self._order) or any(r.status == "running" for r in self._runs.values())

    # -- worker ---------------------------------------------------------------

    def _work(self) -> None:
        while True:
            run = self._queue.get()
            if run is None:
                return
            with self._lock:
                if run.run_id in self._order:
                    self._order.remove(run.run_id)
            run.status = "running"
            try:
                pipeline = self._pipeline_factory(run.spec_path, run.command, run.run_id,
                                                  lambda e: run.add_event(e.to_dict()), run.driver)
                run.result = pipeline.run()
                run.name = run.result.name or run.name
            except Exception as err:  # never let one bad run stop the queue
                run.add_event({"run_id": run.run_id, "stage": "report", "status": "finished", "ts": _now(),
                               "result": "error", "message": f"Internal error: {err}"})
            finally:
                run.status = "finished"

    def _prune(self) -> None:
        """Forget the oldest finished runs beyond MAX_RUNS_KEPT (their reports stay on disk)."""
        while len(self._runs) > MAX_RUNS_KEPT:
            oldest = next((rid for rid, r in self._runs.items() if r.finished), None)
            if oldest is None:
                return
            del self._runs[oldest]


def wait_until_finished(run: Run, timeout: float = 60.0) -> bool:
    """For tests and scripts: block until a run has finished."""
    deadline = time.monotonic() + timeout
    while not run.finished and time.monotonic() < deadline:
        time.sleep(0.05)
    return run.finished
