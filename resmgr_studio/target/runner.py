"""Deploy, start, test and stop a generated driver on the QNX target (spec §5.2).

Each operation is one short POSIX shell script sent over the transport, so a
whole run costs only a handful of ssh round trips. The scripts use nothing but
standard sh, `kill` and `sleep`, which QNX 8.0 provides; that also lets the test
suite run them on the host against stand-in binaries.

On the target, every device gets its own folder:

    <remote_dir>/<name>/
        <name>_resmgr   the driver
        <name>_test     the verification client
        driver.pid      PID of the running driver
        driver.log      everything the driver printed
"""

from __future__ import annotations

import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from resmgr_studio.target.config import TargetConfig
from resmgr_studio.target.transport import CommandResult, TargetError, Transport
from resmgr_studio.verify import CheckResult, TestReport, parse_line, parse_output

START_TIMEOUT_S = 5.0
STOP_GRACE_S = 3.0
LOG_LINES = 200

# Exit codes used by the remote scripts, so failures can be explained precisely.
_EXIT_NO_DIR = 90
_EXIT_PATH_BUSY = 91
_EXIT_DIED = 92
_EXIT_NO_PATH = 93
_EXIT_PATH_REMAINS = 94


@dataclass(frozen=True)
class TargetInfo:
    system: str
    release: str
    arch: str
    hostname: str
    rtt_ms: float

    def to_dict(self) -> dict[str, object]:
        return {"system": self.system, "release": self.release, "arch": self.arch,
                "hostname": self.hostname, "rtt_ms": self.rtt_ms}


@dataclass(frozen=True)
class StartResult:
    pid: int
    stopped_leftover: bool


@dataclass(frozen=True)
class StopResult:
    was_running: bool
    forced: bool


@dataclass
class TestRun:
    report: TestReport
    exit_code: int


@dataclass
class DeviceRun:
    """Everything one deploy → start → test → stop cycle produced."""

    name: str
    test: TestRun | None = None
    stop: StopResult | None = None
    logs: str = ""
    error: TargetError | None = None
    timings_ms: dict[str, float] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.error is None and self.test is not None and self.test.report.ok


def _q(value: str) -> str:
    return shlex.quote(value)


def _ticks(seconds: float) -> int:
    """Remote loops poll every 0.1 s."""
    return max(1, int(round(seconds * 10)))


class TargetRunner:
    def __init__(self, config: TargetConfig, transport: Transport) -> None:
        self.config = config
        self.transport = transport

    def device_dir(self, name: str) -> str:
        return f"{self.config.remote_dir}/{name}"

    # -- check ----------------------------------------------------------------

    def check(self) -> TargetInfo:
        """Confirm the target is reachable and is QNX 8.x on x86_64."""
        result = self.transport.run("uname -s; uname -r; uname -p; uname -n", timeout=self.config.connect_timeout_s + 10)
        lines = result.stdout.split()
        if not result.ok or len(lines) < 4:
            raise TargetError(f"The target answered, but 'uname' failed: {result.stderr.strip() or result.stdout.strip()}",
                              "Check that the target is a QNX system.")
        system, release, arch, hostname = lines[:4]
        info = TargetInfo(system, release, arch, hostname, result.duration_ms)
        if system != "QNX":
            raise TargetError(f"The target is running {system} {release}, not QNX.",
                              "Check 'host' and 'port' in target.yaml point at the QNX VM.")
        if not release.startswith("8."):
            raise TargetError(f"The target runs QNX {release}; ResMgr Studio needs QNX 8.0.",
                              "Rebuild the VM from QNX SDP 8.0 with scripts/qnx-vm/build-image.sh.")
        if arch != "x86_64":
            raise TargetError(f"The target is {arch}; the generated Makefile builds for x86_64.",
                              "Use an x86_64 QNX target, or build with TARGET=gcc_ntoaarch64le.")
        return info

    # -- deploy ---------------------------------------------------------------

    def binaries(self, project_dir: Path, name: str) -> list[Path]:
        return [project_dir / "bin" / f"{name}_resmgr", project_dir / "bin" / f"{name}_test"]

    def deploy(self, project_dir: Path, name: str) -> None:
        """Copy the built driver and test client into the device's folder on the target."""
        d = self.device_dir(name)
        files = self.binaries(project_dir, name)
        for f in files:
            if not f.is_file():
                raise TargetError(f"{f} does not exist.", f"Build the project first: cd {project_dir} && make")
        # Remove the old binaries first: one may still be running, and replacing
        # a running executable in place can fail.
        prep = self.transport.run(f"mkdir -p {_q(d)} && rm -f {_q(d)}/{_q(name)}_resmgr {_q(d)}/{_q(name)}_test")
        if not prep.ok:
            raise TargetError(f"Could not create {d} on the target: {prep.stderr.strip()}",
                              "Check that 'remote_dir' in target.yaml is writable on the target.")
        self.transport.copy(files, d)
        mode = self.transport.run(f"chmod +x {_q(d)}/{_q(name)}_resmgr {_q(d)}/{_q(name)}_test")
        if not mode.ok:
            raise TargetError(f"Could not make the binaries executable: {mode.stderr.strip()}")

    # -- start ----------------------------------------------------------------

    def start(self, name: str, path: str, timeout_s: float = START_TIMEOUT_S) -> StartResult:
        """Start the driver in the background and wait until its path exists.

        A driver left over from an earlier run is stopped first. If the path is
        still taken after that, something else owns it and we stop with an error.
        """
        d, p = _q(self.device_dir(name)), _q(path)
        grace = _ticks(STOP_GRACE_S)
        script = f"""
cd {d} 2>/dev/null || exit {_EXIT_NO_DIR}
leftover=0
if [ -f driver.pid ]; then
    old=$(cat driver.pid)
    if [ -n "$old" ] && kill -0 "$old" 2>/dev/null; then
        leftover=1
        kill -TERM "$old" 2>/dev/null
        i=0; while kill -0 "$old" 2>/dev/null && [ $i -lt {grace} ]; do sleep 0.1; i=$((i+1)); done
        kill -KILL "$old" 2>/dev/null
    fi
    rm -f driver.pid
fi
if [ -e {p} ] && command -v slay >/dev/null 2>&1; then
    slay -f {_q(name)}_resmgr >/dev/null 2>&1 && leftover=1
fi
i=0; while [ -e {p} ] && [ $i -lt {grace} ]; do sleep 0.1; i=$((i+1)); done
[ -e {p} ] && exit {_EXIT_PATH_BUSY}
nohup ./{_q(name)}_resmgr > driver.log 2>&1 < /dev/null &
pid=$!
echo "$pid" > driver.pid
i=0
while [ $i -lt {_ticks(timeout_s)} ]; do
    if [ -e {p} ]; then echo "$pid $leftover"; exit 0; fi
    kill -0 "$pid" 2>/dev/null || exit {_EXIT_DIED}
    sleep 0.1; i=$((i+1))
done
exit {_EXIT_NO_PATH}
"""
        result = self.transport.run(script, timeout=timeout_s + 2 * STOP_GRACE_S + 10)
        if result.ok:
            pid, leftover = result.stdout.split()[:2]
            return StartResult(pid=int(pid), stopped_leftover=leftover == "1")

        if result.returncode == _EXIT_NO_DIR:
            raise TargetError(f"{self.device_dir(name)} does not exist on the target.", "Deploy the driver first.")
        if result.returncode == _EXIT_PATH_BUSY:
            raise TargetError(f"{path} is already registered by another process on the target.",
                              f"Stop that process (for example: slay {name}_resmgr) and try again.")
        log = self._tail_log(name)
        if result.returncode == _EXIT_DIED:
            raise TargetError(f"The driver exited before creating {path}." + _log_suffix(log),
                              "The driver log above usually says why.")
        if result.returncode == _EXIT_NO_PATH:
            self.stop(name, path)
            raise TargetError(f"The driver did not create {path} within {timeout_s:g} s." + _log_suffix(log))
        raise TargetError(f"Starting the driver failed (exit {result.returncode}): {result.stderr.strip()}")

    # -- test -----------------------------------------------------------------

    def test(self, name: str, on_check: Callable[[CheckResult], None] | None = None) -> TestRun:
        """Run the verification client, reporting each check as soon as it arrives."""
        d = _q(self.device_dir(name))

        def handle(line: str) -> None:
            if on_check is not None:
                parsed = parse_line(line)
                if isinstance(parsed, CheckResult):
                    on_check(parsed)

        result: CommandResult = self.transport.stream(f"cd {d} && ./{_q(name)}_test", handle)
        report = parse_output(result.stdout.splitlines())
        if result.stderr.strip():
            report.stray_lines.extend(result.stderr.strip().splitlines())
        return TestRun(report=report, exit_code=result.returncode)

    # -- stop -----------------------------------------------------------------

    def stop(self, name: str, path: str, grace_s: float = STOP_GRACE_S) -> StopResult:
        """Stop the driver: SIGTERM, then SIGKILL after the grace period. Confirms the path is gone."""
        d, p = _q(self.device_dir(name)), _q(path)
        script = f"""
cd {d} 2>/dev/null || {{ echo "0 0"; exit 0; }}
[ -f driver.pid ] || {{ echo "0 0"; exit 0; }}
pid=$(cat driver.pid)
if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then rm -f driver.pid; echo "0 0"; exit 0; fi
kill -TERM "$pid" 2>/dev/null
i=0; while kill -0 "$pid" 2>/dev/null && [ $i -lt {_ticks(grace_s)} ]; do sleep 0.1; i=$((i+1)); done
forced=0
if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid" 2>/dev/null; forced=1; fi
rm -f driver.pid
i=0; while [ -e {p} ] && [ $i -lt 20 ]; do sleep 0.1; i=$((i+1)); done
echo "1 $forced"
[ -e {p} ] && exit {_EXIT_PATH_REMAINS}
exit 0
"""
        result = self.transport.run(script, timeout=grace_s + 10)
        if result.returncode == _EXIT_PATH_REMAINS:
            raise TargetError(f"The driver was stopped but {path} is still registered.",
                              f"Another process may own it; check with: ls -l {path}")
        if not result.ok:
            raise TargetError(f"Stopping the driver failed (exit {result.returncode}): {result.stderr.strip()}")
        running, forced = result.stdout.split()[:2]
        return StopResult(was_running=running == "1", forced=forced == "1")

    # -- logs -----------------------------------------------------------------

    def logs(self, name: str, lines: int = LOG_LINES) -> str:
        """The last lines the driver printed during this run."""
        return self._tail_log(name, lines)

    def _tail_log(self, name: str, lines: int = 20) -> str:
        try:
            result = self.transport.run(f"tail -n {int(lines)} {_q(self.device_dir(name))}/driver.log 2>/dev/null")
        except TargetError:
            return ""
        return result.stdout

    # -- the whole cycle ------------------------------------------------------

    def run_device(self, project_dir: Path, name: str, path: str,
                   on_check: Callable[[CheckResult], None] | None = None,
                   on_stage: Callable[[str], None] | None = None) -> DeviceRun:
        """deploy → start → test → stop, always stopping the driver once it may have started."""
        run = DeviceRun(name=name)

        def stage(label: str) -> float:
            if on_stage is not None:
                on_stage(label)
            return time.monotonic()

        def done(label: str, began: float) -> None:
            run.timings_ms[label] = round((time.monotonic() - began) * 1000, 1)

        started = False
        try:
            t = stage("deploy")
            self.deploy(project_dir, name)
            done("deploy", t)

            t = stage("start")
            started = True  # from here on, the driver may be running
            self.start(name, path)
            done("start", t)

            t = stage("test")
            run.test = self.test(name, on_check)
            done("test", t)
        except TargetError as err:
            run.error = err
        finally:
            if started:
                t = stage("stop")
                try:
                    run.stop = self.stop(name, path)
                except TargetError as err:
                    run.error = run.error or err
                done("stop", t)
                run.logs = self.logs(name)
        return run


def _log_suffix(log: str) -> str:
    log = log.strip()
    return f"\nDriver log:\n{log}" if log else ""
