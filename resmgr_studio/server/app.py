"""The dashboard's HTTP API (spec §8.2).

Specs always arrive as YAML text in the request body and are validated before
use; the API never reads or writes a path chosen by the client. Everything a
run produces goes under the server's own output folder.

Start it with `resmgr serve`. By default it listens on 127.0.0.1 only.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from importlib import resources
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from resmgr_studio import __version__
from resmgr_studio.generator import generate
from resmgr_studio.handwritten import KNOWN_BUG_FLAGS, REFERENCE_DRIVERS, DriverSource, reference_driver
from resmgr_studio.pipeline import PLANS, Pipeline, new_run_id
from resmgr_studio.server.runs import RunManager
from resmgr_studio.spec import DeviceSpec, SpecError, load_spec_text
from resmgr_studio.spec.schema import json_schema
from resmgr_studio.target import (
    SshTransport,
    TargetConfig,
    TargetConfigError,
    TargetError,
    TargetRunner,
    Transport,
    load_target_config,
)

MAX_SPEC_BYTES = 64 * 1024
MAX_DRIVER_BYTES = 256 * 1024
MAX_DRIVER_FILES = 16
DRIVER_FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}\.[ch]")
TARGET_STATUS_TTL_S = 10.0
SSE_POLL_S = 0.05
SSE_HEARTBEAT_S = 15.0
TEMPLATES = ("thermo", "doorlock", "led", "blank")


# --------------------------------------------------------------------------
# Request bodies
# --------------------------------------------------------------------------


class SpecBody(BaseModel):
    yaml: str = Field(..., description="The device spec as YAML text.")


class DriverBody(BaseModel):
    files: dict[str, str] = Field(..., description="The driver's source files, {file name: text}: .c and .h only.")
    bugs: list[str] = Field(default_factory=list, description="Planted bugs to switch on, e.g. BUG_RANGE.")


class RunBody(SpecBody):
    command: str = Field("run", description="run (the full pipeline) or test (use the existing build).")
    driver: DriverBody | None = Field(None, description="A hand-written driver to check instead of the generated one.")


# --------------------------------------------------------------------------
# Target status, cached
# --------------------------------------------------------------------------


class TargetStatus:
    """`resmgr target check`, cached for a few seconds so the header can poll it cheaply."""

    def __init__(self, config_loader: Callable[[], TargetConfig],
                 transport_factory: Callable[[TargetConfig], Transport], ttl_s: float = TARGET_STATUS_TTL_S) -> None:
        self._load = config_loader
        self._transport_factory = transport_factory
        self._ttl = ttl_s
        self._cached: dict[str, Any] | None = None
        self._at = 0.0
        self._lock = threading.Lock()

    def get(self, refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            if not refresh and self._cached is not None and time.monotonic() - self._at < self._ttl:
                return self._cached
            self._cached = self._check()
            self._at = time.monotonic()
            return self._cached

    def _check(self) -> dict[str, Any]:
        checked_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        try:
            config = self._load()
        except TargetConfigError as err:
            return {"connected": False, "error": err.message, "hint": "Fix target.yaml, or run: resmgr target init --force",
                    "checked_at": checked_at}
        base = {"address": config.address, "checked_at": checked_at}
        try:
            info = TargetRunner(config, self._transport_factory(config)).check()
        except TargetError as err:
            return {**base, "connected": False, "error": err.message, "hint": err.hint}
        return {**base, "connected": True, **info.to_dict()}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _check_size(text: str) -> None:
    if len(text.encode("utf-8")) > MAX_SPEC_BYTES:
        raise HTTPException(413, f"The spec is larger than {MAX_SPEC_BYTES // 1024} KB.")


def _validate(text: str) -> tuple[DeviceSpec | None, list[dict[str, str]]]:
    _check_size(text)
    try:
        return load_spec_text(text), []
    except SpecError as err:
        return None, [i.to_dict() for i in err.issues]


def _check_driver(body: DriverBody) -> None:
    """Driver sources are text with safe names, within limits; compiler flags only from known bugs."""
    if not body.files:
        raise HTTPException(400, "Add at least one .c file for the driver.")
    if len(body.files) > MAX_DRIVER_FILES:
        raise HTTPException(400, f"A driver may have at most {MAX_DRIVER_FILES} files.")
    for name in body.files:
        if not DRIVER_FILE_NAME.fullmatch(name):
            raise HTTPException(400, f"'{name}' is not an allowed file name: use letters, digits, '_', '-' and "
                                     "'.', ending in .c or .h.")
    if not any(n.endswith(".c") for n in body.files):
        raise HTTPException(400, "The driver needs at least one .c file.")
    if sum(len(t.encode("utf-8")) for t in body.files.values()) > MAX_DRIVER_BYTES:
        raise HTTPException(413, f"The driver sources are larger than {MAX_DRIVER_BYTES // 1024} KB in total.")
    unknown = sorted(set(body.bugs) - KNOWN_BUG_FLAGS)
    if unknown:
        raise HTTPException(400, f"Unknown bug flag(s): {', '.join(unknown)}. "
                                 f"Choose from: {', '.join(sorted(KNOWN_BUG_FLAGS))}.")


def _spec_summary(spec: DeviceSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "path": spec.path,
        "description": spec.description,
        "state_fields": len(spec.state),
        "commands": len(spec.commands),
        "read_only": spec.is_read_only,
        "write_target": spec.write_target.name if spec.write_target else None,
    }


def _starter(name: str) -> str:
    return resources.files("resmgr_studio.spec").joinpath("starters", f"{name}.yaml").read_text("utf-8")


def _sse(data: dict[str, Any], event: str | None = None, event_id: int | None = None) -> str:
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    if event is not None:
        lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data)}")
    return "\n".join(lines) + "\n\n"


# --------------------------------------------------------------------------
# The app
# --------------------------------------------------------------------------


def create_app(
    output_dir: Path = Path("build"),
    target_config_path: Path | None = None,
    target_config: TargetConfig | None = None,
    transport_factory: Callable[[TargetConfig], Transport] | None = None,
    static_dir: Path | None = None,
) -> FastAPI:
    output_dir = output_dir.resolve()
    specs_dir = output_dir / "runs" / "specs"
    drivers_dir = output_dir / "runs" / "drivers"
    factory = transport_factory or SshTransport

    def load_config() -> TargetConfig:
        return target_config if target_config is not None else load_target_config(target_config_path)

    def make_pipeline(spec_path: Path, command: str, run_id: str, listener,
                      driver: DriverSource | None = None) -> Pipeline:
        return Pipeline(spec_path, command, output_dir=output_dir, target_config=target_config,
                        target_config_path=target_config_path, transport_factory=factory,
                        listeners=[listener], run_id=run_id, driver=driver)

    runs = RunManager(make_pipeline)
    target_status = TargetStatus(load_config, factory)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        runs.start()
        yield
        runs.stop()

    app = FastAPI(title="ResMgr Studio", version=__version__, lifespan=lifespan,
                  description="Contract testing for QNX resource managers: generate a driver from a contract, or check your own.")
    app.state.runs = runs
    app.state.target_status = target_status
    app.state.output_dir = output_dir

    # -- basics ---------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": __version__, "busy": runs.busy()}

    @app.get("/api/target")
    def target(refresh: bool = False) -> dict[str, Any]:
        return target_status.get(refresh=refresh)

    @app.get("/api/schema")
    def schema() -> dict[str, Any]:
        return json_schema()

    # -- templates ------------------------------------------------------------

    @app.get("/api/templates")
    def templates() -> list[dict[str, Any]]:
        out = []
        for name in TEMPLATES:
            text = _starter(name)
            spec, _ = _validate(text)
            out.append({"name": name, "description": spec.description if spec else ""})
        return out

    @app.get("/api/templates/{name}")
    def template(name: str) -> dict[str, str]:
        if name not in TEMPLATES:
            raise HTTPException(404, f"No template called '{name}'. Choose from: {', '.join(TEMPLATES)}.")
        return {"name": name, "yaml": _starter(name)}

    # -- spec tools -----------------------------------------------------------

    @app.post("/api/spec/validate")
    def validate(body: SpecBody) -> dict[str, Any]:
        spec, issues = _validate(body.yaml)
        if spec is None:
            return {"valid": False, "issues": issues}
        return {"valid": True, "issues": [], "spec": _spec_summary(spec)}

    @app.post("/api/generate")
    def generate_files(body: SpecBody) -> JSONResponse:
        spec, issues = _validate(body.yaml)
        if spec is None:
            return JSONResponse({"valid": False, "issues": issues}, status_code=422)
        files = generate(spec, body.yaml)
        return JSONResponse({"valid": True, "name": spec.name, "files": files})

    # -- runs -----------------------------------------------------------------

    @app.post("/api/runs", status_code=202)
    def start_run(body: RunBody) -> dict[str, Any]:
        if body.command not in ("run", "test"):
            raise HTTPException(400, "command must be 'run' or 'test'.")
        _check_size(body.yaml)
        if body.driver is not None:
            _check_driver(body.driver)
        spec, _ = _validate(body.yaml)
        run_id = new_run_id()
        specs_dir.mkdir(parents=True, exist_ok=True)
        spec_path = specs_dir / f"{run_id}.yaml"
        spec_path.write_text(body.yaml, encoding="utf-8")

        command, driver, bugs = body.command, None, []
        if body.driver is not None:
            # The sources are written under our own output folder; names were checked above.
            folder = drivers_dir / run_id
            folder.mkdir(parents=True, exist_ok=True)
            for name, text in body.driver.files.items():
                (folder / name).write_text(text, encoding="utf-8")
            bugs = sorted(set(body.driver.bugs))
            driver = DriverSource(sorted(folder / n for n in body.driver.files if n.endswith(".c")),
                                  cflags=" ".join(f"-D{b}" for b in bugs))
            command = "check"
        run = runs.submit(spec_path, command, name=spec.name if spec else None, run_id=run_id,
                          driver=driver, bugs=bugs)
        return run.summary(position=runs.position(run.run_id))

    @app.get("/api/drivers/reference")
    def reference_drivers() -> list[dict[str, Any]]:
        """The hand-written reference drivers, with the planted bugs the fault lab can switch on."""
        return [d for d in (reference_driver(name) for name in REFERENCE_DRIVERS) if d is not None]

    @app.get("/api/runs")
    def list_runs(limit: int = 20) -> list[dict[str, Any]]:
        return [r.summary(position=runs.position(r.run_id)) for r in runs.recent(max(1, min(limit, 50)))]

    def _get_run(run_id: str):
        run = runs.get(run_id)
        if run is None:
            raise HTTPException(404, f"No run with id '{run_id}'.")
        return run

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        run = _get_run(run_id)
        out = run.summary(position=runs.position(run_id))
        out["report"] = run.result.to_dict() if run.result is not None else None
        return out

    @app.get("/api/runs/{run_id}/report.json")
    def download_report(run_id: str) -> JSONResponse:
        run = _get_run(run_id)
        if run.result is None:
            raise HTTPException(409, "This run has not finished yet.")
        name = run.result.name or "spec"
        return JSONResponse(run.result.to_dict(),
                            headers={"Content-Disposition": f'attachment; filename="{name}-{run_id}-report.json"'})

    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request) -> StreamingResponse:
        """Server-Sent Events: every event of the run, from the start or from Last-Event-ID."""
        run = _get_run(run_id)
        last = request.headers.get("last-event-id")
        start = int(last) + 1 if last and last.isdigit() else 0

        async def stream() -> AsyncIterator[str]:
            index = start
            quiet_since = time.monotonic()
            while True:
                if await request.is_disconnected():
                    return
                fresh = run.events_since(index)
                for event in fresh:
                    yield _sse(event, event_id=event["seq"])
                index += len(fresh)
                if fresh:
                    quiet_since = time.monotonic()
                if run.finished and not run.events_since(index):
                    summary = run.summary()
                    yield _sse(summary, event="end")
                    return
                if time.monotonic() - quiet_since > SSE_HEARTBEAT_S:
                    yield ": keep-alive\n\n"
                    quiet_since = time.monotonic()
                await asyncio.sleep(SSE_POLL_S)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/plans")
    def plans() -> dict[str, list[str]]:
        return {k: list(v) for k, v in PLANS.items()}

    # -- the built dashboard --------------------------------------------------

    if static_dir is not None and (static_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="dashboard")
    else:
        @app.get("/", include_in_schema=False)
        def root() -> dict[str, Any]:
            return {"name": "ResMgr Studio API", "version": __version__, "docs": "/docs",
                    "note": "The dashboard has not been built yet; the API is available under /api."}

    return app
