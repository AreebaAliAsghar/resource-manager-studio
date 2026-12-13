"""Pipeline engine: runs the stages and publishes events (spec §7).

One `Pipeline` takes a spec from YAML to a verified report:

    validate → generate → build → deploy → start → test → stop → report

Every step is published as an `Event`. The CLI prints them with Rich and the
dashboard will stream the same events to the browser, so both always show the
same thing.

Guarantees:
- Once the driver may have started, `stop` always runs, whatever failed.
- `report` always runs (when part of the plan) and writes build/<name>/report.json,
  so a failed run still leaves a record of what happened.
- Only one pipeline uses a given target at a time (a lock file per target).
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from resmgr_studio.contract import Promise, coverage, coverage_summary, line_for, term_lines, with_lines
from resmgr_studio.exit_codes import ExitCode
from resmgr_studio.generator import check_project, generate, write_project
from resmgr_studio.handwritten import (
    DriverSource,
    build_driver,
    certificate,
    implementation_record,
    junit_xml,
    sha256_text,
    test_client_record,
    write_json,
)
from resmgr_studio.spec import DeviceSpec, SpecError, load_spec
from resmgr_studio.target import (
    DriverError,
    SshTransport,
    TargetConfig,
    TargetConfigError,
    TargetError,
    TargetRunner,
    Transport,
    load_target_config,
)
from resmgr_studio.verify import CheckResult, TestReport

STAGES = ("validate", "generate", "build", "deploy", "start", "test", "stop", "report")

# Which stages each command runs.
PLANS: dict[str, tuple[str, ...]] = {
    "build": ("validate", "generate", "build"),
    "deploy": ("validate", "generate", "build", "deploy"),
    "test": ("validate", "deploy", "start", "test", "stop", "report"),
    "run": STAGES,
    "check": STAGES,  # the same stages, with a hand-written driver in place of the generated one
}
CHECK_SUFFIX = "-check"  # build/<name>-check/ keeps a checked driver apart from the generated one

RUN_HISTORY = 20
BUILD_TIMEOUT_S = 300
LOCK_WAIT_S = 300.0
# How the test client marks the check during which the driver stopped running (spec §4.4).
DRIVER_STOPPED = "the driver stopped running during this check"


# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    """One thing that happened during a run.

    status is one of: started, log, check, passed, failed, skipped, finished.
    """

    run_id: str
    stage: str
    status: str
    ts: str
    message: str = ""
    line: str | None = None
    check: dict[str, Any] | None = None
    duration_ms: float | None = None
    hint: str | None = None
    result: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"run_id": self.run_id, "stage": self.stage, "status": self.status, "ts": self.ts}
        for key in ("message", "line", "check", "duration_ms", "hint", "result"):
            value = getattr(self, key)
            if value not in (None, ""):
                out[key] = value
        return out


Listener = Callable[[Event], None]


class StageFailed(Exception):
    """Raised inside a stage to stop the run with a user-facing message."""

    def __init__(self, message: str, exit_code: ExitCode, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.hint = hint


# --------------------------------------------------------------------------
# Result
# --------------------------------------------------------------------------


@dataclass
class StageRecord:
    stage: str
    status: str = "pending"  # pending, passed, failed, skipped
    duration_ms: float = 0.0
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"stage": self.stage, "status": self.status, "duration_ms": self.duration_ms, "message": self.message}


@dataclass
class PipelineResult:
    run_id: str
    command: str
    spec_path: str
    name: str | None = None
    device_path: str | None = None
    result: str = "error"  # pass, fail, error
    exit_code: ExitCode = ExitCode.OK
    failed_stage: str | None = None
    error: str | None = None
    hint: str | None = None
    stages: list[StageRecord] = field(default_factory=list)
    report: TestReport | None = None
    spec_issues: list[dict[str, str]] = field(default_factory=list)
    build_log: list[str] = field(default_factory=list)
    driver_log: str = ""
    driver_exit: str | None = None  # e.g. "crashed with SIGSEGV (memory fault)" if the driver died early
    target: dict[str, Any] | None = None
    started_at: str = ""
    duration_ms: float = 0.0
    project_dir: str | None = None
    report_path: str | None = None
    coverage: list[Promise] = field(default_factory=list)
    implementation: dict[str, Any] | None = None
    contract: dict[str, Any] | None = None
    test_client: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)
    certificate_path: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == ExitCode.OK

    def stage(self, name: str) -> StageRecord | None:
        return next((s for s in self.stages if s.stage == name), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "command": self.command,
            "spec": self.spec_path,
            "name": self.name,
            "path": self.device_path,
            "result": self.result,
            "exit_code": int(self.exit_code),
            "failed_stage": self.failed_stage,
            "error": self.error,
            "hint": self.hint,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
            "target": self.target,
            "stages": [s.to_dict() for s in self.stages],
            "tests": self.report.to_dict() if self.report is not None else None,
            "spec_issues": self.spec_issues,
            "build_log": self.build_log,
            "driver_log": self.driver_log,
            "driver_exit": self.driver_exit,
            "project_dir": self.project_dir,
            "coverage": [p.to_dict() for p in self.coverage],
            "coverage_summary": coverage_summary(self.coverage) if self.coverage else None,
            "implementation": self.implementation,
            "contract": self.contract,
            "test_client": self.test_client,
            "notes": self.notes,
            "certificate_path": self.certificate_path,
        }


# --------------------------------------------------------------------------
# The QNX build environment
# --------------------------------------------------------------------------


def check_qnx_environment() -> str | None:
    """Return a description of what is missing from the QNX build environment, or None."""
    missing = [v for v in ("QNX_HOST", "QNX_TARGET") if not os.environ.get(v)]
    if missing:
        return f"The QNX environment is not set up ({' and '.join(missing)} not set)."
    if shutil.which("qcc") is None:
        return "qcc is not on PATH."
    if shutil.which("make") is None:
        return "make is not installed."
    return None


QNX_ENV_HINT = "Run: source ~/qnx800/qnxsdp-env.sh   (then try again in the same terminal)"


# --------------------------------------------------------------------------
# One run at a time per target
# --------------------------------------------------------------------------


def _lock_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "resmgr-studio"


@contextmanager
def target_lock(config: TargetConfig, on_wait: Callable[[], None] | None = None,
                wait_s: float | None = None) -> Iterator[None]:
    """Hold an exclusive lock on the target for the duration of the block."""
    if wait_s is None:
        wait_s = LOCK_WAIT_S
    try:
        import fcntl
    except ImportError:  # not POSIX: no cross-process lock, but the tool runs in WSL/Linux
        yield
        return

    lock_dir = _lock_dir()
    lock_dir.mkdir(parents=True, exist_ok=True)
    safe_host = "".join(ch if ch.isalnum() or ch in ".-" else "_" for ch in config.host)
    path = lock_dir / f"target-{safe_host}-{config.port}.lock"
    with path.open("a+") as fh:
        deadline = time.monotonic() + wait_s
        announced = False
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not announced and on_wait is not None:
                    on_wait()
                    announced = True
                if time.monotonic() >= deadline:
                    raise TargetError(
                        f"Another run has been using the target for over {wait_s:g} s.",
                        "Wait for it to finish, or stop it, and try again.",
                    ) from None
                time.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# --------------------------------------------------------------------------
# The pipeline
# --------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_run_id() -> str:
    return f"r_{secrets.token_hex(3)}"


class Pipeline:
    def __init__(
        self,
        spec_path: Path,
        command: str = "run",
        output_dir: Path = Path("build"),
        target_config: TargetConfig | None = None,
        target_config_path: Path | None = None,
        transport_factory: Callable[[TargetConfig], Transport] | None = None,
        listeners: list[Listener] | None = None,
        run_id: str | None = None,
        driver: DriverSource | None = None,
        junit_path: Path | None = None,
    ) -> None:
        if command not in PLANS:
            raise ValueError(f"unknown command {command!r}")
        if (command == "check") != (driver is not None):
            raise ValueError("a hand-written driver is given with the check command, and only with it")
        self.driver = driver
        self.junit_path = junit_path
        self.spec_path = spec_path
        self.command = command
        self.plan = PLANS[command]
        self.output_dir = output_dir
        self._target_config = target_config
        self._target_config_path = target_config_path
        self._transport_factory = transport_factory
        self.listeners = list(listeners or [])
        self.run_id = run_id or new_run_id()

        self.spec: DeviceSpec | None = None
        self.result = PipelineResult(run_id=self.run_id, command=command, spec_path=str(spec_path))
        self._runner: TargetRunner | None = None
        self._driver_may_run = False
        self._watchdog_stopped_driver = False
        self._spec_text_cache: str | None = None

    # -- events ---------------------------------------------------------------

    def emit(self, stage: str, status: str, **fields: Any) -> Event:
        event = Event(run_id=self.run_id, stage=stage, status=status, ts=_now(), **fields)
        for listener in self.listeners:
            listener(event)
        return event

    # -- helpers --------------------------------------------------------------

    @property
    def project_dir(self) -> Path:
        assert self.spec is not None
        return self.output_dir / (self.spec.name + (CHECK_SUFFIX if self.driver is not None else ""))

    def _runner_for_target(self) -> TargetRunner:
        if self._runner is None:
            try:
                config = self._target_config or load_target_config(self._target_config_path)
            except TargetConfigError as err:
                raise StageFailed(err.message, ExitCode.TARGET_ERROR,
                                  "Fix the file, or recreate it with: resmgr target init --force") from err
            self._target_config = config
            factory = self._transport_factory or SshTransport
            self._runner = TargetRunner(config, factory(config))
        return self._runner

    # -- running --------------------------------------------------------------

    def run(self) -> PipelineResult:
        res = self.result
        res.started_at = _now()
        res.stages = [StageRecord(s) for s in self.plan]
        began = time.monotonic()
        failure: StageFailed | None = None

        stage_impl: dict[str, Callable[[], str]] = {
            "validate": self._validate,
            "generate": self._generate,
            "build": self._build,
            "deploy": self._deploy,
            "start": self._start,
            "test": self._test,
        }
        target_stages = [s for s in self.plan if s in ("deploy", "start", "test", "stop")]

        def run_stages(stages: list[str]) -> None:
            nonlocal failure
            for name in stages:
                if failure is not None:
                    self._skip(name)
                    continue
                failure = self._run_stage(name, stage_impl[name])

        main_stages = [s for s in self.plan if s not in ("stop", "report")]
        pre_target = [s for s in main_stages if s not in target_stages]
        on_target = [s for s in main_stages if s in target_stages]

        run_stages(pre_target)
        if on_target and failure is None:
            try:
                runner = self._runner_for_target()
                with target_lock(runner.config, on_wait=lambda: self.emit(
                        on_target[0], "log", line="Waiting for another run to finish with the target…")):
                    run_stages(on_target)
                    if "stop" in self.plan:
                        self._stop_stage()
            except StageFailed as err:
                failure = failure or err
                self._fail_first_pending(err)
            except TargetError as err:  # the lock could not be taken
                failure = failure or StageFailed(err.message, ExitCode.TARGET_ERROR, err.hint)
                self._fail_first_pending(failure)
        for name in on_target:
            self._skip(name)
        if "stop" in self.plan:
            self._skip("stop")

        # Decide the outcome. A fault in the driver (failed checks, a crash, a hang)
        # is a "fail" with exit code 1; anything that stopped the run is an "error".
        if failure is not None:
            res.exit_code = failure.exit_code
            res.result = "fail" if failure.exit_code == ExitCode.TESTS_FAILED else "error"
            res.error, res.hint = failure.message, failure.hint or None
        elif res.report is not None and not res.report.ok:
            res.result, res.exit_code = "fail", ExitCode.TESTS_FAILED
            fatal = next((c for c in res.report.checks if c.detail.startswith(DRIVER_STOPPED)), None)
            if fatal is not None:
                how = res.driver_exit or "stopped running"
                res.error = f"{fatal.check}: the driver {how} while handling this request."
        elif res.driver_exit is not None:
            res.result, res.exit_code = "fail", ExitCode.TESTS_FAILED
            res.error = f"The driver {res.driver_exit} before it was stopped."
        else:
            res.result, res.exit_code = "pass", ExitCode.OK

        if self.spec is not None and res.report is not None:
            res.coverage = coverage(self.spec, self._spec_text(), res.report.checks)

        res.duration_ms = round((time.monotonic() - began) * 1000, 1)
        if "report" in self.plan:
            self._report_stage()
        self.emit("report" if "report" in self.plan else self.plan[-1], "finished", result=res.result,
                  duration_ms=res.duration_ms, message=res.error or "")
        return res

    def _run_stage(self, name: str, impl: Callable[[], str]) -> StageFailed | None:
        record = self.result.stage(name)
        assert record is not None
        self.emit(name, "started")
        t = time.monotonic()
        try:
            message = impl()
        except DriverError as err:
            if err.log:
                self.result.driver_log = err.log
            failure = StageFailed(err.message, ExitCode.TESTS_FAILED, err.hint)
            self._close(record, "failed", t, err.message)
            self.emit(name, "failed", message=err.message, hint=err.hint or None, duration_ms=record.duration_ms)
            self.result.failed_stage = self.result.failed_stage or name
            return failure
        except StageFailed as err:
            self._close(record, "failed", t, err.message)
            self.emit(name, "failed", message=err.message, hint=err.hint or None, duration_ms=record.duration_ms)
            self.result.failed_stage = self.result.failed_stage or name
            return err
        except TargetError as err:
            failure = StageFailed(err.message, ExitCode.TARGET_ERROR, err.hint)
            self._close(record, "failed", t, err.message)
            self.emit(name, "failed", message=err.message, hint=err.hint or None, duration_ms=record.duration_ms)
            self.result.failed_stage = self.result.failed_stage or name
            return failure
        status = "passed"
        if name == "test" and self.result.report is not None and not self.result.report.ok:
            status = "failed"
            self.result.failed_stage = self.result.failed_stage or name
        self._close(record, status, t, message)
        self.emit(name, status, message=message, duration_ms=record.duration_ms)
        return None

    @staticmethod
    def _close(record: StageRecord, status: str, began: float, message: str) -> None:
        record.status = status
        record.duration_ms = round((time.monotonic() - began) * 1000, 1)
        record.message = message

    def _skip(self, name: str) -> None:
        record = self.result.stage(name)
        if record is not None and record.status == "pending":
            record.status = "skipped"
            self.emit(name, "skipped")

    def _fail_first_pending(self, err: StageFailed) -> None:
        for record in self.result.stages:
            if record.status == "pending" and record.stage not in ("stop", "report"):
                record.status = "failed"
                record.message = err.message
                self.result.failed_stage = self.result.failed_stage or record.stage
                self.emit(record.stage, "failed", message=err.message, hint=err.hint or None)
                return

    def _spec_text(self) -> str:
        if self._spec_text_cache is None:
            try:
                self._spec_text_cache = self.spec_path.read_text(encoding="utf-8")
            except OSError:
                self._spec_text_cache = ""
        return self._spec_text_cache

    # -- the stages -----------------------------------------------------------

    def _validate(self) -> str:
        try:
            self.spec = load_spec(self.spec_path)
        except SpecError as err:
            self.result.spec_issues = [i.to_dict() for i in err.issues]
            n = len(err.issues)
            for issue in err.issues:
                self.emit("validate", "log", line=f"{issue.path + ': ' if issue.path else ''}{issue.message}")
            raise StageFailed(f"{self.spec_path} has {n} problem{'s' if n != 1 else ''}.", ExitCode.INVALID_SPEC,
                              f"See the details above, or run: resmgr validate {self.spec_path}") from err
        self.result.name = self.spec.name
        self.result.device_path = self.spec.path
        self.result.project_dir = str(self.project_dir)
        return f"{self.spec.name} → {self.spec.path}"

    def _generate(self) -> str:
        assert self.spec is not None
        if self.driver is not None:
            files = check_project(self.spec, self._spec_text())
            write_project(files, self.project_dir)
            return f"contract header and test client in {self.project_dir}"
        files = generate(self.spec, self.spec_path.read_text(encoding="utf-8"))
        write_project(files, self.project_dir)
        return f"{len(files)} files in {self.project_dir}"

    def _build(self) -> str:
        problem = check_qnx_environment()
        if problem:
            raise StageFailed(problem, ExitCode.BUILD_FAILED, QNX_ENV_HINT)
        if self.driver is not None:
            return self._build_handwritten()
        try:
            proc = subprocess.run(["make"], cwd=self.project_dir, capture_output=True, text=True,
                                  timeout=BUILD_TIMEOUT_S, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as err:
            raise StageFailed(f"The build took longer than {BUILD_TIMEOUT_S} s.", ExitCode.BUILD_FAILED) from err
        lines = (proc.stdout + proc.stderr).splitlines()
        self.result.build_log = lines
        for line in lines:
            self.emit("build", "log", line=line)
        if proc.returncode != 0:
            first = next((line.strip() for line in lines if "error" in line.lower()), "")
            detail = f": {first}" if first else ""
            raise StageFailed(f"The build failed{detail}", ExitCode.BUILD_FAILED,
                              f"The full compiler output is above. The generated code is in {self.project_dir}.")
        compiled = sum(1 for line in lines if line.startswith("qcc "))
        return "up to date" if compiled == 0 else f"compiled {compiled} program{'s' if compiled != 1 else ''} with qcc"

    def _build_handwritten(self) -> str:
        """Build the test client from the contract, then the developer's driver against the contract header."""
        assert self.spec is not None and self.driver is not None
        name = self.spec.name
        try:
            proc = subprocess.run(["make", f"bin/{name}_test"], cwd=self.project_dir, capture_output=True,
                                  text=True, timeout=BUILD_TIMEOUT_S, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as err:
            raise StageFailed(f"The build took longer than {BUILD_TIMEOUT_S} s.", ExitCode.BUILD_FAILED) from err
        lines = (proc.stdout + proc.stderr).splitlines()
        for line in lines:
            self.emit("build", "log", line=line)
        if proc.returncode != 0:
            self.result.build_log = lines
            raise StageFailed("The test client did not build.", ExitCode.BUILD_FAILED,
                              f"The compiler output is above. The test client is in {self.project_dir}/test.")

        built = build_driver(self.driver, self.project_dir / "src", self.project_dir / "bin" / f"{name}_resmgr")
        for line in built.lines:
            self.emit("build", "log", line=line)
        self.result.build_log = lines + built.lines
        if not built.ok:
            first = built.first_error
            raise StageFailed(f"Your driver did not build{': ' + first if first else '.'}", ExitCode.BUILD_FAILED,
                              f"It is compiled against {self.project_dir / 'src' / (name + '_devctl.h')}; "
                              "the full compiler output is above.")
        warnings = sum(1 for line in built.lines if "warning:" in line)
        how = "its Makefile" if self.driver.is_makefile else "qcc"
        note = f", {warnings} warning{'s' if warnings != 1 else ''}" if warnings else ""
        return f"built your driver with {how}{note}, and the test client"

    def _deploy(self) -> str:
        assert self.spec is not None
        runner = self._runner_for_target()
        missing = [p for p in runner.binaries(self.project_dir, self.spec.name) if not p.is_file()]
        if missing:
            raise StageFailed(f"{missing[0]} has not been built.", ExitCode.BUILD_FAILED,
                              f"Build it first: resmgr build {self.spec_path}")
        if self.result.target is None:
            self.result.target = runner.check().to_dict()
        runner.deploy(self.project_dir, self.spec.name)
        return f"to {runner.config.address}:{runner.device_dir(self.spec.name)}"

    def _start(self) -> str:
        assert self.spec is not None
        runner = self._runner_for_target()
        self._driver_may_run = True
        args = self.driver.arg_list if self.driver is not None else None
        started = runner.start(self.spec.name, self.spec.path, args=args)
        note = ", replaced a driver left from an earlier run" if started.stopped_leftover else ""
        return f"{self.spec.path} is up (pid {started.pid}{note})"

    def _test(self) -> str:
        assert self.spec is not None
        runner = self._runner_for_target()

        lines = term_lines(self._spec_text())

        def on_check(check: CheckResult) -> None:
            self.emit("test", "check", check={
                "check": check.check, "status": check.status, "expected": check.expected,
                "actual": check.actual, "detail": check.detail, "ms": check.ms,
                "group": check.group, "contract": check.contract,
                "contract_line": line_for(check.contract, lines) if check.contract else None})

        run = runner.test(self.spec.name, on_check)
        run.report.checks = with_lines(run.report.checks, self._spec_text())
        self.result.report = run.report
        r = run.report
        total = len(r.checks)
        if run.timed_out:
            self._watchdog_stopped_driver = True
            after = f" after '{run.last_check}'" if run.last_check else " before the first check"
            raise StageFailed(
                f"The driver stopped answering{after}: the test client got no reply for {run.timeout_s:g} s "
                "and was stopped.",
                ExitCode.TESTS_FAILED,
                "A handler is probably stuck (an endless loop, or a wait that never ends). "
                "The driver log below shows the last thing it did.",
            )
        if not r.complete:
            return f"the test client stopped early after {total} checks (exit {run.exit_code})"
        if r.ok:
            return f"{r.passed_count}/{total} checks passed"
        return f"{r.failed_count} of {total} checks failed" + (f", {r.skipped_count} skipped" if r.skipped_count else "")

    def _stop_stage(self) -> None:
        """Always runs once the driver may have started; skipped otherwise."""
        if not self._driver_may_run or self.spec is None or self._runner is None:
            return
        record = self.result.stage("stop")
        assert record is not None
        self.emit("stop", "started")
        t = time.monotonic()
        try:
            stopped = self._runner.stop(self.spec.name, self.spec.path)
        except TargetError as err:
            self._close(record, "failed", t, err.message)
            self.emit("stop", "failed", message=err.message, hint=err.hint or None, duration_ms=record.duration_ms)
            raise StageFailed(err.message, ExitCode.TARGET_ERROR, err.hint) from err
        finally:
            self.result.driver_log = self._runner.logs(self.spec.name)
        if stopped.forced:
            message = "stopped (forced with SIGKILL: it ignored SIGTERM for 3 s)"
            self.result.notes.append("The driver did not exit on SIGTERM; it was stopped with SIGKILL. "
                                     "This is not a contract failure, because the contract does not cover shutdown.")
        elif stopped.was_running:
            message = f"stopped; {self.spec.path} removed"
        elif self._watchdog_stopped_driver:
            message = "the hung driver had already been killed by the test watchdog"
        elif stopped.exit_description:
            self.result.driver_exit = stopped.exit_description
            message = f"the driver was no longer running: it {stopped.exit_description}"
        else:
            message = "the driver was no longer running"
        self._close(record, "passed", t, message)
        self.emit("stop", "passed", message=message, duration_ms=record.duration_ms)

    def _report_stage(self) -> None:
        record = self.result.stage("report")
        assert record is not None
        self.emit("report", "started")
        t = time.monotonic()
        try:
            path = self._write_report()
        except OSError as err:
            self._close(record, "failed", t, f"could not save the report: {err}")
            self.emit("report", "failed", message=record.message, duration_ms=record.duration_ms)
            return
        self._close(record, "passed", t, str(path))
        self.emit("report", "passed", message=record.message, duration_ms=record.duration_ms)

    def _write_report(self) -> Path:
        res = self.result
        spec_text = self._spec_text()
        res.contract = {"path": str(self.spec_path), "sha256": sha256_text(spec_text) if spec_text else None}
        if self.spec is not None:
            res.implementation = implementation_record(self.driver, self.project_dir, self.spec.name)
            res.test_client = test_client_record(self.project_dir, self.spec.name)
            if "test" in self.plan:
                cert_path = self.project_dir / "certificate.json"
                res.certificate_path = str(cert_path)
        data = res.to_dict()
        if res.certificate_path:
            write_json(Path(res.certificate_path), certificate(data))
        if self.junit_path is not None:
            self.junit_path.parent.mkdir(parents=True, exist_ok=True)
            self.junit_path.write_text(junit_xml(data), encoding="utf-8")
        text = json.dumps(data, indent=2) + "\n"
        runs_dir = self.output_dir / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        stamp = res.started_at.replace(":", "").replace("-", "").replace(".", "")[:15]
        history = runs_dir / f"{stamp}_{res.run_id}.json"
        history.write_text(text, encoding="utf-8")
        _prune_history(runs_dir, RUN_HISTORY)
        if self.spec is None:  # no valid spec, so no project folder: the history entry is the report
            res.report_path = str(history)
            return history
        path = self.project_dir / "report.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        res.report_path = str(path)
        return path


def _prune_history(runs_dir: Path, keep: int) -> None:
    reports = sorted(runs_dir.glob("*.json"))
    for old in reports[:-keep]:
        try:
            old.unlink()
        except OSError:
            pass


def run_pipeline(spec_path: Path, command: str = "run", **kwargs: Any) -> PipelineResult:
    return Pipeline(spec_path, command, **kwargs).run()
