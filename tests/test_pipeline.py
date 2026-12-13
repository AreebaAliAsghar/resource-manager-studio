"""Tests for the pipeline and the build/deploy/test/run commands (spec §6, §7).

These run the real pipeline on the host, with two stand-ins for QNX:

- a fake `qcc` on PATH that "compiles" by writing small shell scripts, so the
  build stage really runs `make` on the generated Makefile;
- the local transport from test_target.py, so the target stages really start,
  test and stop processes. Device paths such as /dev/thermo are mapped into a
  temporary folder.

Environment variables steer the stand-ins: FAKE_QCC_MODE=error makes the
build fail, FAKE_TEST_MODE=fail makes a check fail.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from resmgr_studio import pipeline as pipeline_module
from resmgr_studio.cli import app
from resmgr_studio.exit_codes import ExitCode
from resmgr_studio.pipeline import PLANS, Event, Pipeline, target_lock
from resmgr_studio.target import CommandResult, TargetConfig, TargetUnreachable
from test_target import LocalTransport

pytestmark = pytest.mark.skipif(shutil.which("make") is None or shutil.which("sh") is None,
                                reason="needs make and a POSIX shell")

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

FAKE_QCC = r"""#!/bin/sh
# Stand-in for qcc: writes a shell script in place of each program.
out=""; prev=""
for a in "$@"; do [ "$prev" = "-o" ] && out="$a"; prev="$a"; done
if [ "$FAKE_QCC_MODE" = error ]; then
    echo "src/device_resmgr.c:42:5: error: 'statee' undeclared" >&2
    exit 1
fi
base=$(basename "$out")
name=${base%_*}
case "$base" in
*_resmgr)
    cat > "$out" <<EOF
#!/bin/sh
P="\$FAKE_DEV_ROOT/dev/$name"
if [ "\$FAKE_DRIVER_MODE" = crash ]; then
    echo "[$name] cannot read calibration file: No such file or directory" >&2
    exit 1
fi
trap 'rm -f "\$P"; exit 0' TERM
[ "\$FAKE_DRIVER_MODE" = stubborn ] && trap '' TERM
# Plays the kernel's part: the path disappears when the driver dies, even by SIGKILL.
( while kill -0 \$\$ 2>/dev/null; do sleep 0.05; done; rm -f "\$P" ) &
echo "[$name] ready on /dev/$name"
[ \$# -gt 0 ] && echo "[$name] args:\$(printf ' <%s>' "\$@")"
touch "\$P"
while :; do sleep 0.05; done
EOF
    ;;
*_test)
    cat > "$out" <<EOF
#!/bin/sh
P="\$FAKE_DEV_ROOT/dev/$name"
if [ -e "\$P" ]; then s=pass; else s=fail; fi
echo "{\"check\":\"path_exists\",\"status\":\"\$s\",\"expected\":\"character device\",\"actual\":\"\$s\",\"detail\":\"\",\"ms\":0.1}"
if [ "\$FAKE_TEST_MODE" = hang ]; then
    exec sleep 30
fi
if [ "\$FAKE_TEST_MODE" = fail ]; then
    echo '{"check":"read_initial","status":"fail","expected":"22","actual":"0","detail":"","ms":0.1}'
    echo '{"summary":{"passed":1,"failed":1,"skipped":0}}'
    exit 1
fi
echo '{"check":"read_initial","status":"pass","expected":"22","actual":"22","detail":"","ms":0.1}'
echo "{\"summary\":{\"passed\":2,\"failed\":0,\"skipped\":0}}"
EOF
    ;;
esac
chmod +x "$out"
"""


class FakeQnxTransport(LocalTransport):
    """Runs target scripts locally, maps /dev/<name> into a temp folder, and answers uname as QNX."""

    def __init__(self, dev_root: Path) -> None:
        super().__init__()
        self.dev_root = dev_root

    def _map(self, script: str) -> str:
        return re.sub(r"/dev/(?!null\b)", f"{self.dev_root}/dev/", script)

    def run(self, script: str, timeout: float | None = None) -> CommandResult:
        if script.startswith("uname"):
            return CommandResult(0, "QNX\n8.0.0\nx86_64\nfake-vm\n", "", 1.0)
        return super().run(self._map(script), timeout)

    def stream(self, script, on_line, timeout=None) -> CommandResult:
        return super().stream(self._map(script), on_line, timeout)


@pytest.fixture
def qnx(tmp_path: Path, monkeypatch):
    """A fake QNX build environment and target. Returns a helper namespace."""
    tools = tmp_path / "tools"
    tools.mkdir()
    qcc = tools / "qcc"
    qcc.write_text(FAKE_QCC, encoding="utf-8")
    qcc.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{__import__('os').environ['PATH']}")
    monkeypatch.setenv("QNX_HOST", str(tools))
    monkeypatch.setenv("QNX_TARGET", str(tools))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))  # keep the lock away from real runs
    dev_root = tmp_path / "devroot"
    (dev_root / "dev").mkdir(parents=True)
    monkeypatch.setenv("FAKE_DEV_ROOT", str(dev_root))
    monkeypatch.delenv("FAKE_QCC_MODE", raising=False)
    monkeypatch.delenv("FAKE_TEST_MODE", raising=False)
    monkeypatch.delenv("FAKE_DRIVER_MODE", raising=False)
    remote = tmp_path / "target"
    remote.mkdir()

    class Q:
        out = tmp_path / "build"
        config = TargetConfig(remote_dir=str(remote), test_timeout_s=2)
        transports: list[FakeQnxTransport] = []

        @classmethod
        def factory(cls, _config: TargetConfig) -> FakeQnxTransport:
            t = FakeQnxTransport(dev_root)
            cls.transports.append(t)
            return t

        @classmethod
        def pipeline(cls, spec: str | Path = "thermo", command: str = "run", **kwargs) -> Pipeline:
            path = spec if isinstance(spec, Path) else EXAMPLES / f"{spec}.yaml"
            events: list[Event] = kwargs.pop("events", [])
            return Pipeline(path, command, output_dir=cls.out, target_config=cls.config,
                            transport_factory=cls.factory, listeners=[events.append], **kwargs)

        devices = dev_root / "dev"
        target_dir = remote

    Q.transports = []
    yield Q
    # Make sure no stand-in driver outlives the test.
    for pid_file in remote.glob("*/driver.pid"):
        __import__("subprocess").run(["sh", "-c", f"kill -KILL $(cat '{pid_file}') 2>/dev/null"])


def _statuses(result) -> dict[str, str]:
    return {s.stage: s.status for s in result.stages}


# --------------------------------------------------------------------------
# The happy path
# --------------------------------------------------------------------------


def test_run_passes_end_to_end(qnx) -> None:
    events: list[Event] = []
    result = qnx.pipeline("thermo", events=events).run()

    assert result.exit_code == ExitCode.OK, (result.error, result.hint)
    assert result.result == "pass"
    assert list(_statuses(result)) == list(PLANS["run"])
    assert set(_statuses(result).values()) == {"passed"}
    assert result.report is not None and result.report.passed_count == 2
    assert result.target == {"system": "QNX", "release": "8.0.0", "arch": "x86_64", "hostname": "fake-vm",
                             "rtt_ms": 1.0}
    assert "ready on /dev/thermo" in result.driver_log
    assert not (qnx.devices / "thermo").exists()  # stopped and cleaned up

    # Events: every stage starts and passes, in order, and checks stream inside "test".
    started = [e.stage for e in events if e.status == "started"]
    assert started == list(PLANS["run"])
    checks = [e.check["check"] for e in events if e.status == "check"]
    assert checks == ["path_exists", "read_initial"]
    assert events[-1].status == "finished" and events[-1].result == "pass"
    assert len({e.run_id for e in events}) == 1


def test_run_writes_the_report_and_history(qnx) -> None:
    result = qnx.pipeline("thermo").run()
    report = json.loads((qnx.out / "thermo" / "report.json").read_text(encoding="utf-8"))
    assert report["result"] == "pass"
    assert report["exit_code"] == 0
    assert [s["stage"] for s in report["stages"]] == list(PLANS["run"])
    assert report["tests"]["passed"] == 2
    assert "ready on" in report["driver_log"]
    assert result.report_path == str(qnx.out / "thermo" / "report.json")
    history = list((qnx.out / "runs").glob("*.json"))
    assert len(history) == 1 and result.run_id in history[0].name


def test_history_keeps_the_twenty_most_recent(qnx, monkeypatch) -> None:
    runs = qnx.out / "runs"
    runs.mkdir(parents=True)
    for i in range(25):
        (runs / f"20000101T0000{i:02d}_r_old{i:02d}.json").write_text("{}", encoding="utf-8")
    qnx.pipeline("thermo", command="build").run()  # no report stage: history untouched
    assert len(list(runs.glob("*.json"))) == 25
    qnx.pipeline("thermo").run()
    kept = sorted(p.name for p in runs.glob("*.json"))
    assert len(kept) == 20
    assert not any("r_old00" in k for k in kept)


def test_a_second_run_does_not_rebuild(qnx) -> None:
    first = qnx.pipeline("thermo").run()
    second = qnx.pipeline("thermo").run()
    assert first.stage("build").message.startswith("compiled 2")
    assert second.stage("build").message == "up to date"
    assert second.ok


def test_build_command_never_touches_the_target(qnx) -> None:
    result = qnx.pipeline("thermo", command="build").run()
    assert result.ok
    assert list(_statuses(result)) == ["validate", "generate", "build"]
    assert qnx.transports == []
    assert (qnx.out / "thermo" / "bin" / "thermo_resmgr").is_file()
    assert not (qnx.out / "thermo" / "report.json").exists()


def test_deploy_command_copies_but_does_not_start(qnx) -> None:
    result = qnx.pipeline("thermo", command="deploy").run()
    assert result.ok
    assert (qnx.target_dir / "thermo" / "thermo_resmgr").is_file()
    assert not (qnx.target_dir / "thermo" / "driver.pid").exists()


def test_test_command_uses_the_existing_build(qnx) -> None:
    assert qnx.pipeline("thermo", command="build").run().ok
    result = qnx.pipeline("thermo", command="test").run()
    assert result.ok
    assert list(_statuses(result)) == list(PLANS["test"])


def test_test_command_without_a_build_says_how_to_fix_it(qnx) -> None:
    result = qnx.pipeline("thermo", command="test").run()
    assert result.exit_code == ExitCode.BUILD_FAILED
    assert "not been built" in result.error
    assert "resmgr build" in result.hint
    assert _statuses(result)["stop"] == "skipped"


# --------------------------------------------------------------------------
# Failures, each with its exit code
# --------------------------------------------------------------------------


def test_invalid_spec_exits_2_and_skips_the_rest(qnx, tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("name: Thermo\npath: /dev/thermo\n", encoding="utf-8")
    events: list[Event] = []
    result = qnx.pipeline(bad, events=events).run()
    assert result.exit_code == ExitCode.INVALID_SPEC
    assert result.failed_stage == "validate"
    assert result.spec_issues
    statuses = _statuses(result)
    assert statuses["validate"] == "failed"
    assert all(statuses[s] == "skipped" for s in ("generate", "build", "deploy", "start", "test", "stop"))
    assert statuses["report"] == "passed"
    assert result.report_path is not None and "runs" in result.report_path
    assert json.loads(Path(result.report_path).read_text(encoding="utf-8"))["exit_code"] == 2
    assert any(e.status == "log" and e.stage == "validate" for e in events)
    assert qnx.transports == []


def test_build_failure_exits_3_with_the_compiler_output(qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_QCC_MODE", "error")
    result = qnx.pipeline("thermo").run()
    assert result.exit_code == ExitCode.BUILD_FAILED
    assert result.failed_stage == "build"
    assert any("'statee' undeclared" in line for line in result.build_log)
    assert qnx.transports == []
    report = json.loads((qnx.out / "thermo" / "report.json").read_text(encoding="utf-8"))
    assert report["result"] == "error" and report["failed_stage"] == "build"


def test_missing_qnx_environment_exits_3_and_explains(qnx, monkeypatch) -> None:
    monkeypatch.delenv("QNX_HOST")
    result = qnx.pipeline("thermo").run()
    assert result.exit_code == ExitCode.BUILD_FAILED
    assert "QNX_HOST" in result.error
    assert "qnxsdp-env.sh" in result.hint


def test_failing_checks_exit_1_and_still_stop_the_driver(qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_TEST_MODE", "fail")
    result = qnx.pipeline("thermo").run()
    assert result.exit_code == ExitCode.TESTS_FAILED
    assert result.result == "fail"
    assert result.failed_stage == "test"
    statuses = _statuses(result)
    assert statuses["test"] == "failed"
    assert statuses["stop"] == "passed"
    assert [c.check for c in result.report.failures] == ["read_initial"]
    assert not (qnx.devices / "thermo").exists()


def test_a_driver_that_dies_at_startup_is_a_failure_not_an_error(qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_DRIVER_MODE", "crash")
    result = qnx.pipeline("thermo").run()
    assert result.exit_code == ExitCode.TESTS_FAILED
    assert result.result == "fail"
    assert result.failed_stage == "start"
    assert "exited with status 1 before registering /dev/thermo" in result.error
    assert "cannot read calibration file" in result.driver_log
    assert _statuses(result)["test"] == "skipped"


def test_a_hung_driver_fails_quickly_with_a_clear_message(qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_TEST_MODE", "hang")
    began = time.monotonic()
    result = qnx.pipeline("thermo").run()
    assert time.monotonic() - began < 10
    assert result.exit_code == ExitCode.TESTS_FAILED
    assert result.failed_stage == "test"
    assert "stopped answering after 'path_exists'" in result.error
    assert "stuck" in result.hint
    assert result.driver_exit is None  # killed by the watchdog, not a crash
    assert "watchdog" in result.stage("stop").message
    assert not (qnx.devices / "thermo").exists()


def test_cli_explains_a_hung_driver(cli_qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_TEST_MODE", "hang")
    result = cli.invoke(app, ["run", str(EXAMPLES / "thermo.yaml"), "-o", str(cli_qnx.out)])
    assert result.exit_code == 1
    assert "FAIL thermo" in result.output
    assert "stopped answering" in result.output


def test_unreachable_target_exits_4(qnx, monkeypatch) -> None:
    def unreachable(*_a, **_k):
        raise TargetUnreachable("Cannot reach the target at 127.0.0.1:2222.", "Start the VM.")

    monkeypatch.setattr(FakeQnxTransport, "run", unreachable)
    result = qnx.pipeline("thermo").run()
    assert result.exit_code == ExitCode.TARGET_ERROR
    assert result.failed_stage == "deploy"
    assert result.hint == "Start the VM."
    statuses = _statuses(result)
    assert statuses["start"] == statuses["test"] == statuses["stop"] == "skipped"


def test_connection_lost_during_test_still_stops_the_driver(qnx, monkeypatch) -> None:
    def lost(*_a, **_k):
        raise TargetUnreachable("The connection dropped.")

    monkeypatch.setattr(FakeQnxTransport, "stream", lost)
    result = qnx.pipeline("thermo").run()
    assert result.exit_code == ExitCode.TARGET_ERROR
    assert result.failed_stage == "test"
    assert _statuses(result)["stop"] == "passed"
    assert not (qnx.devices / "thermo").exists()


def test_bad_target_settings_exit_4(qnx, tmp_path: Path) -> None:
    cfg = tmp_path / "target.yaml"
    cfg.write_text("port: nope\n", encoding="utf-8")
    result = Pipeline(EXAMPLES / "thermo.yaml", "run", output_dir=qnx.out, target_config_path=cfg).run()
    assert result.exit_code == ExitCode.TARGET_ERROR
    assert result.failed_stage == "deploy"
    assert "port" in result.error


# --------------------------------------------------------------------------
# One run at a time
# --------------------------------------------------------------------------


def test_a_second_run_waits_for_the_target(qnx) -> None:
    events: list[Event] = []
    holding = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with target_lock(qnx.config):
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    holding.wait(5)
    outcome = {}
    runner = threading.Thread(target=lambda: outcome.setdefault("r", qnx.pipeline("thermo", events=events).run()))
    runner.start()
    time.sleep(1.0)
    assert "r" not in outcome  # still waiting
    assert any(e.status == "log" and "Waiting for another run" in (e.line or "") for e in events)
    release.set()
    holder.join(5)
    runner.join(30)
    assert outcome["r"].ok


def test_giving_up_on_a_busy_target_exits_4(qnx, monkeypatch) -> None:
    monkeypatch.setattr(pipeline_module, "LOCK_WAIT_S", 0.5)
    release = threading.Event()
    holding = threading.Event()

    def hold() -> None:
        with target_lock(qnx.config):
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    holding.wait(5)
    try:
        result = qnx.pipeline("thermo").run()
    finally:
        release.set()
        holder.join(5)
    assert result.exit_code == ExitCode.TARGET_ERROR
    assert "Another run" in result.error
    assert result.failed_stage == "deploy"


# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------


def test_event_dicts_leave_out_empty_fields() -> None:
    e = Event(run_id="r_1", stage="build", status="started", ts="t")
    assert e.to_dict() == {"run_id": "r_1", "stage": "build", "status": "started", "ts": "t"}
    e2 = Event(run_id="r_1", stage="report", status="finished", ts="t", result="pass", duration_ms=12.0)
    assert e2.to_dict()["result"] == "pass" and e2.to_dict()["duration_ms"] == 12.0


def test_unknown_command_is_rejected() -> None:
    with pytest.raises(ValueError):
        Pipeline(EXAMPLES / "thermo.yaml", "launch")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

cli = CliRunner()


@pytest.fixture
def cli_qnx(qnx, monkeypatch, tmp_path: Path):
    """Route the CLI's ssh transport to the fake target."""
    monkeypatch.setattr(pipeline_module, "SshTransport", qnx.factory)
    cfg = tmp_path / "target.yaml"
    cfg.write_text(f"remote_dir: {qnx.config.remote_dir}\ntest_timeout_s: 2\n", encoding="utf-8")
    monkeypatch.setenv("RESMGR_TARGET", str(cfg))
    return qnx


def test_cli_run_passes(cli_qnx) -> None:
    result = cli.invoke(app, ["run", str(EXAMPLES / "thermo.yaml"), "-o", str(cli_qnx.out)])
    assert result.exit_code == 0, result.output
    assert "PASS thermo: 2/2 checks passed on QNX 8.0.0" in result.output
    for stage in PLANS["run"]:
        assert stage in result.output
    assert "path_exists" in result.output


def test_cli_run_json(cli_qnx) -> None:
    result = cli.invoke(app, ["run", str(EXAMPLES / "thermo.yaml"), "-o", str(cli_qnx.out), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["result"] == "pass" and data["tests"]["passed"] == 2


def test_cli_failing_checks_exit_1_and_show_the_driver_log(cli_qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_TEST_MODE", "fail")
    result = cli.invoke(app, ["run", str(EXAMPLES / "thermo.yaml"), "-o", str(cli_qnx.out)])
    assert result.exit_code == 1
    assert "FAIL thermo" in result.output
    assert "read_initial" in result.output
    assert "Driver log" in result.output


def test_cli_build_failure_exits_3_and_shows_compiler_output(cli_qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_QCC_MODE", "error")
    result = cli.invoke(app, ["build", str(EXAMPLES / "thermo.yaml"), "-o", str(cli_qnx.out)])
    assert result.exit_code == 3
    assert "'statee' undeclared" in result.output
    assert "Traceback" not in result.output


def test_cli_invalid_spec_exits_2(cli_qnx, tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("name: x\n", encoding="utf-8")
    result = cli.invoke(app, ["run", str(bad), "-o", str(cli_qnx.out)])
    assert result.exit_code == 2
    assert "ERROR" in result.output


def test_cli_unreachable_target_exits_4(cli_qnx, monkeypatch) -> None:
    def unreachable(*_a, **_k):
        raise TargetUnreachable("Cannot reach the target at 127.0.0.1:2222.", "Start it with scripts/qnx-vm/start-vm.sh")

    monkeypatch.setattr(FakeQnxTransport, "run", unreachable)
    result = cli.invoke(app, ["deploy", str(EXAMPLES / "thermo.yaml"), "-o", str(cli_qnx.out)])
    assert result.exit_code == 4
    assert "start-vm.sh" in result.output


@pytest.mark.parametrize("example", ["thermo", "doorlock", "led"])
def test_every_example_runs_through_the_pipeline(qnx, example: str) -> None:
    result = qnx.pipeline(example).run()
    assert result.ok, (result.failed_stage, result.error)
