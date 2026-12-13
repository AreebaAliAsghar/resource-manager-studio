"""Tests for the target runner (spec §5), without a QNX target.

The runner's remote scripts are plain POSIX sh, so `LocalTransport` runs them on
this machine instead of over ssh. Small shell scripts stand in for the driver
and the test client, which lets us exercise real process handling: start-up,
stale PIDs, SIGTERM, the SIGKILL fallback, crashes and timeouts.

The ssh layer itself is tested by faking `subprocess`.
"""

from __future__ import annotations

import shutil
import subprocess
import textwrap
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner

from resmgr_studio.cli import app
from resmgr_studio.target import (
    CommandResult,
    DriverError,
    SshTransport,
    TargetAuthError,
    TargetConfig,
    TargetConfigError,
    TargetError,
    TargetRunner,
    TargetTimeout,
    TargetUnreachable,
    describe_exit,
    load_target_config,
)
from resmgr_studio.target import transport as transport_module

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")

NAME = "thermo"


# --------------------------------------------------------------------------
# A transport that runs the remote scripts locally
# --------------------------------------------------------------------------


class LocalTransport:
    def __init__(self) -> None:
        self.scripts: list[str] = []

    def run(self, script: str, timeout: float | None = None) -> CommandResult:
        self.scripts.append(script)
        start = time.monotonic()
        proc = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=timeout or 30)
        return CommandResult(proc.returncode, proc.stdout, proc.stderr, (time.monotonic() - start) * 1000)

    def stream(self, script: str, on_line: Callable[[str], None], timeout: float | None = None) -> CommandResult:
        self.scripts.append(script)
        start = time.monotonic()
        proc = subprocess.Popen(["sh", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
        out, err, timed_out = transport_module._pump(proc, on_line, timeout or 30)
        assert not timed_out
        return CommandResult(proc.returncode, out, err, (time.monotonic() - start) * 1000)

    def copy(self, files: Sequence[Path], remote_dir: str) -> None:
        for f in files:
            shutil.copy2(f, remote_dir)


DRIVERS = {
    # Registers its "path", removes it on SIGTERM, like a real resource manager.
    # The background watcher plays the kernel's part when it is killed outright.
    "normal": """
        trap 'rm -f "$P"; exit 0' TERM
        ( while kill -0 $$ 2>/dev/null; do sleep 0.05; done; rm -f "$P" ) &
        echo "[thermo] ready on $P"
        touch "$P"
        while :; do sleep 0.05; done
    """,
    # Ignores SIGTERM. The background watcher plays the kernel's part: the path
    # disappears when the process dies.
    "stubborn": """
        trap '' TERM
        ( while kill -0 $$ 2>/dev/null; do sleep 0.05; done; rm -f "$P" ) &
        touch "$P"
        while :; do sleep 0.05; done
    """,
    "crash": """
        echo "[thermo] resmgr_attach failed: Permission denied" >&2
        exit 1
    """,
    # Registers, then dies of a memory fault a moment later.
    "segv": """
        ( while kill -0 $$ 2>/dev/null; do sleep 0.05; done; rm -f "$P" ) &
        touch "$P"
        sleep 0.3
        kill -SEGV $$
    """,
    # Runs, but never registers its path.
    "silent": """
        trap 'exit 0' TERM
        while :; do sleep 0.05; done
    """,
}

TEST_CLIENTS = {
    "pass": """
        echo '{"check":"path_exists","status":"pass","expected":"x","actual":"x","detail":"","ms":0.1}'
        echo '{"check":"read_initial","status":"pass","expected":"22","actual":"22","detail":"","ms":0.1}'
        echo '{"summary":{"passed":2,"failed":0,"skipped":0}}'
    """,
    "fail": """
        echo '{"check":"path_exists","status":"pass","expected":"x","actual":"x","detail":"","ms":0.1}'
        echo '{"check":"read_initial","status":"fail","expected":"22","actual":"0","detail":"","ms":0.1}'
        echo '{"summary":{"passed":1,"failed":1,"skipped":0}}'
        exit 1
    """,
    # Gets stuck waiting for the driver after the first check.
    "hang": """
        echo '{"check":"path_exists","status":"pass","expected":"x","actual":"x","detail":"","ms":0.1}'
        exec sleep 30
    """,
}


def _script(body: str, device_path: Path) -> str:
    return f"#!/bin/sh\nP='{device_path}'\n" + textwrap.dedent(body).lstrip()


class Rig:
    """A fake project (bin/ with stand-in binaries), a fake target folder and a runner."""

    def __init__(self, tmp_path: Path) -> None:
        self.project = tmp_path / "project"
        (self.project / "bin").mkdir(parents=True)
        self.remote = tmp_path / "target"
        self.remote.mkdir()
        self.device = tmp_path / "dev_thermo"
        self.config = TargetConfig(remote_dir=str(self.remote))
        self.transport = LocalTransport()
        self.runner = TargetRunner(self.config, self.transport)

    def build(self, driver: str = "normal", client: str = "pass") -> None:
        for name, body in ((f"{NAME}_resmgr", DRIVERS[driver]), (f"{NAME}_test", TEST_CLIENTS[client])):
            f = self.project / "bin" / name
            f.write_text(_script(body, self.device), encoding="utf-8")
            f.chmod(0o644)  # deploy must make them executable

    @property
    def pid_file(self) -> Path:
        return self.remote / NAME / "driver.pid"

    def kill_everything(self) -> None:
        if self.pid_file.exists():
            subprocess.run(["sh", "-c", f"kill -KILL $(cat '{self.pid_file}') 2>/dev/null"], check=False)


@pytest.fixture
def rig(tmp_path: Path):
    r = Rig(tmp_path)
    yield r
    r.kill_everything()


def _alive(pid: int) -> bool:
    return subprocess.run(["sh", "-c", f"kill -0 {pid} 2>/dev/null"]).returncode == 0


# --------------------------------------------------------------------------
# deploy / start / test / stop
# --------------------------------------------------------------------------


def test_deploy_copies_binaries_and_makes_them_executable(rig: Rig) -> None:
    rig.build()
    rig.runner.deploy(rig.project, NAME)
    for suffix in ("resmgr", "test"):
        f = rig.remote / NAME / f"{NAME}_{suffix}"
        assert f.is_file()
        assert f.stat().st_mode & 0o111


def test_deploy_without_a_build_names_the_fix(rig: Rig) -> None:
    with pytest.raises(TargetError) as exc:
        rig.runner.deploy(rig.project, NAME)
    assert "does not exist" in exc.value.message
    assert "make" in exc.value.hint
    assert rig.transport.scripts == []  # nothing was sent to the target


def test_start_waits_for_the_path_and_stop_removes_it(rig: Rig) -> None:
    rig.build()
    rig.runner.deploy(rig.project, NAME)
    started = rig.runner.start(NAME, str(rig.device))
    assert rig.device.exists()
    assert _alive(started.pid)
    assert not started.stopped_leftover

    stopped = rig.runner.stop(NAME, str(rig.device))
    assert stopped.was_running and not stopped.forced
    assert not rig.device.exists()
    assert not _alive(started.pid)
    assert not rig.pid_file.exists()


def test_stop_falls_back_to_sigkill(rig: Rig) -> None:
    rig.build(driver="stubborn")
    rig.runner.deploy(rig.project, NAME)
    started = rig.runner.start(NAME, str(rig.device))
    began = time.monotonic()
    stopped = rig.runner.stop(NAME, str(rig.device), grace_s=0.5)
    assert stopped.forced
    assert time.monotonic() - began < 5
    assert not _alive(started.pid)
    assert not rig.device.exists()


def test_stop_when_nothing_is_running_is_harmless(rig: Rig) -> None:
    assert rig.runner.stop(NAME, str(rig.device)).was_running is False  # never deployed
    rig.build()
    rig.runner.deploy(rig.project, NAME)
    assert rig.runner.stop(NAME, str(rig.device)).was_running is False  # deployed, never started


def test_a_leftover_driver_is_stopped_before_starting_again(rig: Rig) -> None:
    rig.build()
    rig.runner.deploy(rig.project, NAME)
    first = rig.runner.start(NAME, str(rig.device))
    second = rig.runner.start(NAME, str(rig.device))
    assert second.stopped_leftover
    assert not _alive(first.pid)
    assert _alive(second.pid)
    rig.runner.stop(NAME, str(rig.device))


def test_a_path_owned_by_someone_else_is_reported(rig: Rig) -> None:
    rig.build()
    rig.runner.deploy(rig.project, NAME)
    rig.device.touch()  # registered, but not by a driver we started
    with pytest.raises(TargetError) as exc:
        rig.runner.start(NAME, str(rig.device))
    assert "already registered" in exc.value.message
    assert "slay" in exc.value.hint


def test_a_driver_that_exits_at_startup_is_a_driver_error(rig: Rig) -> None:
    rig.build(driver="crash")
    rig.runner.deploy(rig.project, NAME)
    began = time.monotonic()
    with pytest.raises(DriverError) as exc:
        rig.runner.start(NAME, str(rig.device), timeout_s=3)
    assert time.monotonic() - began < 2.5  # noticed at once, not after the start timeout
    assert "exited with status 1 before registering" in exc.value.message
    assert "resmgr_attach failed" in exc.value.log


def test_a_crash_after_start_is_reported_with_its_signal(rig: Rig) -> None:
    rig.build(driver="segv")
    rig.runner.deploy(rig.project, NAME)
    rig.runner.start(NAME, str(rig.device))
    time.sleep(1.0)
    stopped = rig.runner.stop(NAME, str(rig.device))
    assert not stopped.was_running
    assert stopped.crashed
    assert stopped.exit_status == 139
    assert stopped.exit_description == "crashed with SIGSEGV (memory fault)"


def test_a_hung_test_is_stopped_by_the_watchdog(rig: Rig) -> None:
    rig.build(client="hang")
    rig.runner.deploy(rig.project, NAME)
    started = rig.runner.start(NAME, str(rig.device))
    began = time.monotonic()
    run = rig.runner.test(NAME, timeout_s=1)
    assert time.monotonic() - began < 5
    assert run.timed_out
    assert run.last_check == "path_exists"
    assert not run.report.complete
    time.sleep(0.3)
    assert not _alive(started.pid)  # the watchdog also kills the stuck driver
    assert not rig.runner.stop(NAME, str(rig.device)).was_running


def test_a_healthy_test_returns_promptly(rig: Rig) -> None:
    """Regression: the watchdog once held the session open for its whole time limit."""
    rig.build()
    rig.runner.deploy(rig.project, NAME)
    rig.runner.start(NAME, str(rig.device))
    began = time.monotonic()
    run = rig.runner.test(NAME, timeout_s=20)
    assert time.monotonic() - began < 3
    assert run.report.ok and not run.timed_out
    rig.runner.stop(NAME, str(rig.device))


@pytest.mark.parametrize(
    ("status", "words"),
    [
        (1, "exited with status 1"),
        (0, "exited with status 0"),
        (139, "crashed with SIGSEGV (memory fault)"),
        (134, "crashed with SIGABRT (abort() was called)"),
        (138, "crashed with SIGBUS (bus error)"),  # QNX numbering, not Linux
        (137, "was stopped by SIGKILL (killed)"),
        (200, "crashed with signal 72"),
    ],
)
def test_exit_statuses_in_words(status: int, words: str) -> None:
    assert describe_exit(status) == words


def test_a_driver_that_never_registers_times_out_and_is_stopped(rig: Rig) -> None:
    rig.build(driver="silent")
    rig.runner.deploy(rig.project, NAME)
    with pytest.raises(TargetError) as exc:
        rig.runner.start(NAME, str(rig.device), timeout_s=0.5)
    assert "did not create" in exc.value.message
    assert not rig.pid_file.exists()  # it was stopped, not left behind


def test_start_before_deploy_says_so(rig: Rig) -> None:
    with pytest.raises(TargetError) as exc:
        rig.runner.start(NAME, str(rig.device))
    assert "Deploy" in exc.value.hint


def test_test_streams_each_check_as_it_arrives(rig: Rig) -> None:
    rig.build()
    rig.runner.deploy(rig.project, NAME)
    seen: list[str] = []
    run = rig.runner.test(NAME, on_check=lambda c: seen.append(c.check))
    assert seen == ["path_exists", "read_initial"]
    assert run.exit_code == 0
    assert run.report.ok


def test_a_failing_check_is_reported(rig: Rig) -> None:
    rig.build(client="fail")
    rig.runner.deploy(rig.project, NAME)
    run = rig.runner.test(NAME)
    assert run.exit_code == 1
    assert not run.report.ok
    assert [c.check for c in run.report.failures] == ["read_initial"]


# --------------------------------------------------------------------------
# The whole cycle
# --------------------------------------------------------------------------


def test_run_device_passes_and_cleans_up(rig: Rig) -> None:
    rig.build()
    stages: list[str] = []
    run = rig.runner.run_device(rig.project, NAME, str(rig.device), on_stage=stages.append)
    assert run.ok, run.error
    assert stages == ["deploy", "start", "test", "stop"]
    assert set(run.timings_ms) == {"deploy", "start", "test", "stop"}
    assert run.stop is not None and run.stop.was_running
    assert "ready on" in run.logs
    assert not rig.device.exists()


def test_run_device_always_stops_the_driver_when_tests_fail(rig: Rig) -> None:
    rig.build(client="fail")
    run = rig.runner.run_device(rig.project, NAME, str(rig.device))
    assert not run.ok
    assert run.error is None  # the target worked; the checks failed
    assert run.stop is not None and run.stop.was_running
    assert not rig.device.exists()


def test_run_device_stops_the_driver_when_the_test_client_cannot_run(rig: Rig, monkeypatch) -> None:
    rig.build()

    def broken_stream(*_args, **_kwargs):
        raise TargetUnreachable("connection lost")

    monkeypatch.setattr(rig.transport, "stream", broken_stream)
    run = rig.runner.run_device(rig.project, NAME, str(rig.device))
    assert isinstance(run.error, TargetUnreachable)
    assert run.stop is not None and run.stop.was_running
    assert not rig.device.exists()


def test_run_device_skips_stop_when_deploy_fails(rig: Rig) -> None:
    run = rig.runner.run_device(rig.project, NAME, str(rig.device))  # nothing built
    assert run.error is not None
    assert run.stop is None
    assert "stop" not in run.timings_ms


@pytest.mark.skipif(shutil.which("pgrep") is None, reason="needs pgrep")
def test_ten_runs_leave_nothing_behind(rig: Rig) -> None:
    rig.build()
    for _ in range(10):
        run = rig.runner.run_device(rig.project, NAME, str(rig.device))
        assert run.ok, run.error
        assert run.stop is not None and not run.stop.forced
    assert not rig.device.exists()
    assert not rig.pid_file.exists()
    stray = subprocess.run(["pgrep", "-f", f"{rig.remote}/{NAME}/{NAME}_resmgr"], capture_output=True, text=True)
    assert stray.stdout.strip() == "", f"stray driver processes: {stray.stdout}"


# --------------------------------------------------------------------------
# check()
# --------------------------------------------------------------------------


class ScriptedTransport:
    def __init__(self, stdout: str, returncode: int = 0) -> None:
        self.result = CommandResult(returncode, stdout, "", 12.5)

    def run(self, script: str, timeout: float | None = None) -> CommandResult:
        return self.result


@pytest.mark.parametrize(
    ("uname", "problem"),
    [
        ("QNX\n8.0.0\nx86_64\nresmgr-vm\n", None),
        ("Linux\n6.6.0\nx86_64\nbox\n", "not QNX"),
        ("QNX\n7.1.0\nx86_64\nold\n", "needs QNX 8.0"),
        ("QNX\n8.0.0\naarch64le\npi\n", "x86_64"),
        ("", "uname"),
    ],
)
def test_check_confirms_qnx_8_on_x86_64(uname: str, problem: str | None) -> None:
    runner = TargetRunner(TargetConfig(), ScriptedTransport(uname))  # type: ignore[arg-type]
    if problem is None:
        info = runner.check()
        assert (info.system, info.release, info.arch, info.hostname) == ("QNX", "8.0.0", "x86_64", "resmgr-vm")
        assert info.rtt_ms == 12.5
    else:
        with pytest.raises(TargetError) as exc:
            runner.check()
        assert problem in exc.value.message


# --------------------------------------------------------------------------
# The ssh layer
# --------------------------------------------------------------------------


@pytest.fixture
def key(tmp_path: Path) -> Path:
    k = tmp_path / "id_test"
    k.write_text("not a real key", encoding="utf-8")
    return k


def test_ssh_arguments_for_the_local_vm(key: Path) -> None:
    t = SshTransport(TargetConfig(identity_file=str(key)))
    args = t.ssh_args("uname -s")
    assert args[0] == "ssh"
    assert args[-2:] == ["root@127.0.0.1", "uname -s"]
    assert ["-p", "2222"] == args[args.index("-p"):args.index("-p") + 2]
    assert "BatchMode=yes" in args
    assert "StrictHostKeyChecking=no" in args  # the VM's host key changes with every rebuild


def test_ssh_pins_host_keys_for_remote_targets(key: Path) -> None:
    args = SshTransport(TargetConfig(host="10.0.0.5", identity_file=str(key))).ssh_args("true")
    assert "StrictHostKeyChecking=accept-new" in args
    assert "StrictHostKeyChecking=no" not in args


def test_scp_arguments(key: Path, tmp_path: Path) -> None:
    files = [tmp_path / "a", tmp_path / "b"]
    args = SshTransport(TargetConfig(identity_file=str(key))).scp_args(files, "/tmp/x")
    assert args[0] == "scp"
    assert ["-P", "2222"] == args[args.index("-P"):args.index("-P") + 2]
    assert args[-3:] == [str(files[0]), str(files[1]), "root@127.0.0.1:/tmp/x/"]


def _fake_run(returncode: int, stderr: str = "", stdout: str = ""):
    def run(args, **_kwargs):
        return subprocess.CompletedProcess(args, returncode, stdout, stderr)
    return run


@pytest.mark.parametrize(
    ("stderr", "error", "names"),
    [
        ("ssh: connect to host 127.0.0.1 port 2222: Connection refused", TargetUnreachable, "start-vm.sh"),
        ("ssh: connect to host 10.1.1.1 port 22: Connection timed out", TargetUnreachable, "'host' and 'port'"),
        ("kex_exchange_identification: read: Connection reset by peer", TargetUnreachable, "wait a few seconds"),
        ("root@127.0.0.1: Permission denied (publickey).", TargetAuthError, "'identity_file'"),
        ("something unexpected", TargetError, "target.yaml"),
    ],
)
def test_ssh_failures_become_clear_errors(monkeypatch, key: Path, stderr: str, error: type, names: str) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run(255, stderr))
    with pytest.raises(error) as exc:
        SshTransport(TargetConfig(identity_file=str(key))).run("true")
    assert names in exc.value.hint


def test_remote_exit_codes_are_not_ssh_errors(monkeypatch, key: Path) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run(7, "", "out"))
    result = SshTransport(TargetConfig(identity_file=str(key))).run("exit 7")
    assert result.returncode == 7 and result.stdout == "out"


def test_missing_key_is_reported_before_connecting(monkeypatch, tmp_path: Path) -> None:
    def must_not_run(*_a, **_k):
        raise AssertionError("ssh should not be started")

    monkeypatch.setattr(subprocess, "run", must_not_run)
    with pytest.raises(TargetAuthError) as exc:
        SshTransport(TargetConfig(identity_file=str(tmp_path / "missing"))).run("true")
    assert "does not exist" in exc.value.message


def test_ssh_timeout(monkeypatch, key: Path) -> None:
    def slow(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs.get("timeout", 1))

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(TargetTimeout) as exc:
        SshTransport(TargetConfig(identity_file=str(key))).run("sleep 100", timeout=3)
    assert "command_timeout_s" in exc.value.hint


def test_ssh_not_installed(monkeypatch, key: Path) -> None:
    def missing(*_a, **_k):
        raise FileNotFoundError("ssh")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(TargetError) as exc:
        SshTransport(TargetConfig(identity_file=str(key))).run("true")
    assert "not installed" in exc.value.message


def test_stream_enforces_its_time_limit() -> None:
    proc = subprocess.Popen(["sh", "-c", "echo first; sleep 10; echo never"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    lines: list[str] = []
    began = time.monotonic()
    _out, _err, timed_out = transport_module._pump(proc, lines.append, 0.5)
    assert timed_out
    assert lines == ["first"]
    assert time.monotonic() - began < 5


# --------------------------------------------------------------------------
# target.yaml
# --------------------------------------------------------------------------


def test_defaults_match_the_scripted_vm(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RESMGR_TARGET", raising=False)
    cfg = load_target_config()
    assert cfg.source is None
    assert (cfg.host, cfg.port, cfg.user, cfg.identity_file) == ("127.0.0.1", 2222, "root", "~/.ssh/qnx_vm")
    assert cfg.remote_dir == "/tmp/resmgr-studio"


def test_round_trip_through_yaml(tmp_path: Path) -> None:
    f = tmp_path / "target.yaml"
    f.write_text(TargetConfig(port=2300, remote_dir="/data/rs/").to_yaml(), encoding="utf-8")
    cfg = load_target_config(f)
    assert cfg.port == 2300
    assert cfg.remote_dir == "/data/rs"
    assert cfg.source == f


def test_environment_variable_selects_the_file(monkeypatch, tmp_path: Path) -> None:
    f = tmp_path / "other.yaml"
    f.write_text("port: 2400\n", encoding="utf-8")
    monkeypatch.setenv("RESMGR_TARGET", str(f))
    assert load_target_config().port == 2400


def test_a_named_file_must_exist(tmp_path: Path) -> None:
    with pytest.raises(TargetConfigError) as exc:
        load_target_config(tmp_path / "nope.yaml")
    assert "resmgr target init" in exc.value.message


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("port: 0\n", "port"),
        ("prot: 2222\n", "unknown setting"),
        ("remote_dir: relative/path\n", "absolute"),
        ("remote_dir: /tmp/a b\n", "special characters"),
        ("remote_dir: /\n", "absolute"),
        ("- just\n- a list\n", "settings such as"),
        ("host: [unclosed\n", "Could not read"),
    ],
)
def test_invalid_settings_are_explained(tmp_path: Path, text: str, problem: str) -> None:
    f = tmp_path / "target.yaml"
    f.write_text(text, encoding="utf-8")
    with pytest.raises(TargetConfigError) as exc:
        load_target_config(f)
    assert problem in exc.value.message


# --------------------------------------------------------------------------
# CLI: resmgr target init | check
# --------------------------------------------------------------------------

cli = CliRunner()


def test_target_init_writes_defaults_and_refuses_to_overwrite(tmp_path: Path) -> None:
    f = tmp_path / "target.yaml"
    result = cli.invoke(app, ["target", "init", "-c", str(f)])
    assert result.exit_code == 0, result.output
    assert load_target_config(f).model_dump() == TargetConfig().model_dump()

    again = cli.invoke(app, ["target", "init", "-c", str(f)])
    assert again.exit_code == 4
    assert "--force" in again.output

    forced = cli.invoke(app, ["target", "init", "-c", str(f), "--force"])
    assert forced.exit_code == 0


def test_target_check_success(monkeypatch, key: Path, tmp_path: Path) -> None:
    f = tmp_path / "target.yaml"
    f.write_text(f"identity_file: {key}\n", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run", _fake_run(0, "", "QNX\n8.0.0\nx86_64\nresmgr-vm\n"))
    result = cli.invoke(app, ["target", "check", "-c", str(f)])
    assert result.exit_code == 0, result.output
    assert "QNX 8.0.0 on x86_64" in result.output

    as_json = cli.invoke(app, ["target", "check", "-c", str(f), "--json"])
    assert as_json.exit_code == 0
    assert '"ok": true' in as_json.output


def test_target_check_unreachable_exits_4(monkeypatch, key: Path, tmp_path: Path) -> None:
    f = tmp_path / "target.yaml"
    f.write_text(f"identity_file: {key}\n", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run", _fake_run(255, "ssh: connect to host 127.0.0.1 port 2222: Connection refused"))
    result = cli.invoke(app, ["target", "check", "-c", str(f)])
    assert result.exit_code == 4
    assert "start-vm.sh" in result.output
    assert "Traceback" not in result.output


def test_target_check_with_bad_settings_exits_4(tmp_path: Path) -> None:
    f = tmp_path / "target.yaml"
    f.write_text("port: 99999\n", encoding="utf-8")
    result = cli.invoke(app, ["target", "check", "-c", str(f), "--json"])
    assert result.exit_code == 4
    assert '"ok": false' in result.output
