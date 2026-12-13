"""Deploy, start, test and stop a generated driver on the QNX target (spec §5.2).

Each operation is one short POSIX shell script sent over the transport, so a
whole run costs only a handful of ssh round trips. The scripts use nothing but
standard sh, `kill` and `sleep`, which QNX 8.0 provides; that also lets the test suite run them on the host against stand-in
binaries.

On the target, every device gets its own folder:

    <remote_dir>/<name>/
        <name>_resmgr   the driver
        <name>_test     the verification client
        driver.pid      PID of the running driver
        driver.exit     "<pid> <status>" once the driver has exited
        driver.log      everything the driver printed

The driver runs under a tiny shell supervisor that waits for it and records how
it ended, so a crash during a test is reported as, say, "crashed with SIGSEGV"
rather than just as a string of failed checks.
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
_EXIT_TEST_TIMEOUT = 95  # the watchdog stopped a test that ran past test_timeout_s

# Signal numbers on QNX (they differ from Linux above 6).
QNX_SIGNALS = {
    1: ("SIGHUP", "hang-up"), 2: ("SIGINT", "interrupted"), 3: ("SIGQUIT", "quit"),
    4: ("SIGILL", "illegal instruction"), 5: ("SIGTRAP", "trap"), 6: ("SIGABRT", "abort() was called"),
    7: ("SIGEMT", "emulator trap"), 8: ("SIGFPE", "arithmetic error"), 9: ("SIGKILL", "killed"),
    10: ("SIGBUS", "bus error"), 11: ("SIGSEGV", "memory fault"), 12: ("SIGSYS", "bad system call"),
    13: ("SIGPIPE", "broken pipe"), 14: ("SIGALRM", "alarm"), 15: ("SIGTERM", "terminated"),
}


def describe_exit(status: int) -> str:
    """Turn a shell exit status into words: 139 → 'crashed with SIGSEGV (memory fault)'."""
    if status > 128:
        signo = status - 128
        name, meaning = QNX_SIGNALS.get(signo, (f"signal {signo}", ""))
        verb = "was stopped by" if signo in (1, 2, 9, 15) else "crashed with"
        return f"{verb} {name}" + (f" ({meaning})" if meaning else "")
    return f"exited with status {status}"


class DriverError(TargetError):
    """The target worked, but the driver itself misbehaved (crashed, hung, never registered).

    This is a fault in the driver, so the pipeline reports it like failed checks
    rather than as a connection problem.
    """

    def __init__(self, message: str, hint: str = "", log: str = "") -> None:
        super().__init__(message, hint)
        self.log = log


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
    exit_status: int | None = None  # how the driver ended, if it had already exited

    @property
    def crashed(self) -> bool:
        """The driver was gone before we stopped it."""
        return not self.was_running and self.exit_status is not None

    @property
    def exit_description(self) -> str | None:
        return describe_exit(self.exit_status) if self.exit_status is not None else None


@dataclass
class TestRun:
    report: TestReport
    exit_code: int
    timed_out: bool = False
    timeout_s: float = 0.0

    @property
    def last_check(self) -> str | None:
        return self.report.checks[-1].check if self.report.checks else None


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
        return self.error is None and self.test is not None and self.test.report.ok and not self.test.timed_out


def _q(value: str) -> str:
    return shlex.quote(value)


def _ticks(seconds: float) -> int:
    """Remote loops poll every 0.1 s."""
    return max(1, int(round(seconds * 10)))


def _exit_status_from(text: str, pid: str | int | None = None) -> int | None:
    """Parse '<pid> <status>' as written by the supervisor; ignore a stale record from another PID."""
    parts = text.split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        return None
    if pid is not None and parts[0] != str(pid):
        return None
    return int(parts[1])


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

    def start(self, name: str, path: str, timeout_s: float = START_TIMEOUT_S,
              args: list[str] | None = None) -> StartResult:
        """Start the driver in the background and wait until its path exists.

        A driver left over from an earlier run is stopped first. If the path is
        still taken after that, something else owns it and we stop with an error.
        `args` are passed to the driver, each one quoted for the shell.
        """
        d, p, n = _q(self.device_dir(name)), _q(path), _q(name)
        grace = _ticks(STOP_GRACE_S)
        command = " ".join([f"./{name}_resmgr", *(_q(a) for a in args or [])])
        supervisor = _q(f'{command} & echo $! > driver.pid; wait $!; echo "$! $?" > driver.exit')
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
    slay -f {n}_resmgr >/dev/null 2>&1 && leftover=1
fi
i=0; while [ -e {p} ] && [ $i -lt {grace} ]; do sleep 0.1; i=$((i+1)); done
[ -e {p} ] && exit {_EXIT_PATH_BUSY}
rm -f driver.exit
nohup sh -c {supervisor} > driver.log 2>&1 < /dev/null &
i=0; while [ ! -s driver.pid ] && [ $i -lt 30 ]; do sleep 0.1; i=$((i+1)); done
pid=$(cat driver.pid 2>/dev/null)
[ -n "$pid" ] || exit {_EXIT_DIED}
i=0
while [ $i -lt {_ticks(timeout_s)} ]; do
    if [ -e {p} ]; then echo "$pid $leftover"; exit 0; fi
    if ! kill -0 "$pid" 2>/dev/null; then
        j=0; while [ ! -s driver.exit ] && [ $j -lt 10 ]; do sleep 0.1; j=$((j+1)); done
        cat driver.exit 2>/dev/null
        exit {_EXIT_DIED}
    fi
    sleep 0.1; i=$((i+1))
done
exit {_EXIT_NO_PATH}
"""
        result = self.transport.run(script, timeout=timeout_s + 2 * STOP_GRACE_S + 15)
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
            status = _exit_status_from(result.stdout)
            how = describe_exit(status) if status is not None else "exited"
            raise DriverError(f"The driver {how} before registering {path}.",
                              "Its log usually says why.", log)
        if result.returncode == _EXIT_NO_PATH:
            self.stop(name, path)
            raise DriverError(f"The driver did not create {path} within {timeout_s:g} s.",
                              "Check that it calls resmgr_attach() for this path. Its log may say more.", log)
        raise TargetError(f"Starting the driver failed (exit {result.returncode}): {result.stderr.strip()}")

    # -- test -----------------------------------------------------------------

    def test(self, name: str, on_check: Callable[[CheckResult], None] | None = None,
             timeout_s: float | None = None) -> TestRun:
        """Run the verification client, reporting each check as soon as it arrives.

        The client is limited to `timeout_s` on the target itself, so a driver
        that stops answering cannot hang the run: the client is killed and the
        run reports which check it was stuck after.
        """
        limit = float(timeout_s if timeout_s is not None else self.config.test_timeout_s)
        d, n = _q(self.device_dir(name)), _q(name)

        def handle(line: str) -> None:
            if on_check is not None:
                parsed = parse_line(line)
                if isinstance(parsed, CheckResult):
                    on_check(parsed)

        # A watchdog enforces the limit. Killing only the client is not enough on
        # QNX: a client waiting for a reply cannot die until the server replies,
        # so a hung driver would keep it alive. The watchdog therefore kills the
        # client first (the kill stays pending while it waits) and then the
        # driver, which releases the client straight into its pending kill, so
        # it cannot run further checks against a dead driver. Once it fires,
        # the watchdog ignores the main script's TERM so it always finishes.
        # All three of the watchdog's standard streams must be redirected, or it
        # holds the ssh session open until its sleep ends (measured: every run
        # took the full limit). When the test finishes first, the trap ends the
        # sleep so nothing lingers on the target.
        script = f"""
cd {d} || exit {_EXIT_NO_DIR}
rm -f test.timeout
./{n}_test &
tp=$!
( trap 'kill "$sp" 2>/dev/null; exit 0' TERM
  sleep {int(limit)} & sp=$!
  wait "$sp"
  if kill -0 "$tp" 2>/dev/null; then
      trap '' TERM
      echo hung > test.timeout
      kill -KILL "$tp" 2>/dev/null
      dp=$(cat driver.pid 2>/dev/null)
      [ -n "$dp" ] && kill -KILL "$dp" 2>/dev/null
  fi ) < /dev/null > /dev/null 2>&1 &
wp=$!
wait "$tp"; st=$?
kill "$wp" 2>/dev/null
if [ -f test.timeout ]; then
    wait "$wp" 2>/dev/null   # let the watchdog finish killing the driver
    rm -f test.timeout
    exit {_EXIT_TEST_TIMEOUT}
fi
exit $st
"""
        result: CommandResult = self.transport.stream(script, handle, timeout=limit + 15)
        if result.returncode == _EXIT_NO_DIR:
            raise TargetError(f"{self.device_dir(name)} does not exist on the target.", "Deploy the driver first.")
        report = parse_output(result.stdout.splitlines())
        if result.stderr.strip():
            report.stray_lines.extend(result.stderr.strip().splitlines())
        timed_out = result.returncode == _EXIT_TEST_TIMEOUT
        return TestRun(report=report, exit_code=result.returncode, timed_out=timed_out, timeout_s=limit)

    # -- stop -----------------------------------------------------------------

    def stop(self, name: str, path: str, grace_s: float = STOP_GRACE_S) -> StopResult:
        """Stop the driver: SIGTERM, then SIGKILL after the grace period. Confirms the path is gone.

        If the driver had already exited, the result says how (exit status or signal).
        """
        d, p = _q(self.device_dir(name)), _q(path)
        script = f"""
cd {d} 2>/dev/null || {{ echo "0 0 -"; exit 0; }}
[ -f driver.pid ] || {{ echo "0 0 -"; exit 0; }}
pid=$(cat driver.pid)
if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
    st=-
    j=0; while [ ! -s driver.exit ] && [ $j -lt 10 ]; do sleep 0.1; j=$((j+1)); done
    if [ -s driver.exit ]; then set -- $(cat driver.exit); [ "$1" = "$pid" ] && st=$2; fi
    rm -f driver.pid
    i=0; while [ -e {p} ] && [ $i -lt 20 ]; do sleep 0.1; i=$((i+1)); done
    echo "0 0 $st"
    [ -e {p} ] && exit {_EXIT_PATH_REMAINS}
    exit 0
fi
kill -TERM "$pid" 2>/dev/null
i=0; while kill -0 "$pid" 2>/dev/null && [ $i -lt {_ticks(grace_s)} ]; do sleep 0.1; i=$((i+1)); done
forced=0
if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid" 2>/dev/null; forced=1; fi
rm -f driver.pid
i=0; while [ -e {p} ] && [ $i -lt 20 ]; do sleep 0.1; i=$((i+1)); done
echo "1 $forced -"
[ -e {p} ] && exit {_EXIT_PATH_REMAINS}
exit 0
"""
        result = self.transport.run(script, timeout=grace_s + 15)
        if result.returncode == _EXIT_PATH_REMAINS:
            raise TargetError(f"The driver was stopped but {path} is still registered.",
                              f"Another process may own it; check with: ls -l {path}")
        if not result.ok:
            raise TargetError(f"Stopping the driver failed (exit {result.returncode}): {result.stderr.strip()}")
        running, forced, status = (result.stdout.split() + ["-", "-", "-"])[:3]
        return StopResult(was_running=running == "1", forced=forced == "1",
                          exit_status=int(status) if status.lstrip("-").isdigit() else None)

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
