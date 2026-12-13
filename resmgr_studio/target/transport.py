"""How commands and files reach the target.

`Transport` is the small interface the runner needs: run a shell script on the
target, run one while streaming its output, and copy files across. `SshTransport`
implements it with the system's ssh and scp. The test suite swaps in a transport
that runs the same scripts on the local machine.

Every failure becomes a `TargetError` whose message names the setting to check,
so the CLI never has to show a stack trace.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from resmgr_studio.target.config import TargetConfig

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class TargetError(Exception):
    """Something went wrong talking to the target. `message` is user-facing."""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message if not hint else f"{message}\n{hint}")
        self.message = message
        self.hint = hint


class TargetUnreachable(TargetError):
    pass


class TargetAuthError(TargetError):
    pass


class TargetTimeout(TargetError):
    pass


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    duration_ms: float

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class Transport(Protocol):
    def run(self, script: str, timeout: float | None = None) -> CommandResult: ...

    def stream(self, script: str, on_line: Callable[[str], None],
               timeout: float | None = None) -> CommandResult: ...

    def copy(self, files: Sequence[Path], remote_dir: str) -> None: ...


class SshTransport:
    """Runs scripts on the target with `ssh` and copies files with `scp`."""

    def __init__(self, config: TargetConfig) -> None:
        self.config = config

    # -- argument building ----------------------------------------------------

    def _common_options(self) -> list[str]:
        c = self.config
        opts = [
            "-i", str(c.identity_path),
            "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes",
            "-o", f"ConnectTimeout={c.connect_timeout_s}",
            "-o", "ServerAliveInterval=5",
            "-o", "ServerAliveCountMax=3",
            "-o", "LogLevel=ERROR",
        ]
        if c.host in LOOPBACK_HOSTS:
            # A local VM gets a fresh host key every time its image is rebuilt,
            # so pinning it would only produce false alarms.
            opts += ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null"]
        else:
            opts += ["-o", "StrictHostKeyChecking=accept-new"]
        return opts

    def ssh_args(self, script: str) -> list[str]:
        c = self.config
        return ["ssh", *self._common_options(), "-p", str(c.port), f"{c.user}@{c.host}", script]

    def scp_args(self, files: Sequence[Path], remote_dir: str) -> list[str]:
        c = self.config
        return ["scp", "-q", *self._common_options(), "-P", str(c.port),
                *(str(f) for f in files), f"{c.user}@{c.host}:{remote_dir}/"]

    # -- operations -----------------------------------------------------------

    def run(self, script: str, timeout: float | None = None) -> CommandResult:
        self._check_identity()
        limit = timeout if timeout is not None else self.config.command_timeout_s
        start = time.monotonic()
        try:
            proc = subprocess.run(self.ssh_args(script), capture_output=True, text=True,
                                  timeout=limit + self.config.connect_timeout_s, stdin=subprocess.DEVNULL)
        except FileNotFoundError as err:
            raise _no_ssh() from err
        except subprocess.TimeoutExpired as err:
            raise self._timeout(limit) from err
        result = CommandResult(proc.returncode, proc.stdout, proc.stderr, _ms_since(start))
        self._raise_for_ssh_failure(result)
        return result

    def stream(self, script: str, on_line: Callable[[str], None],
               timeout: float | None = None) -> CommandResult:
        self._check_identity()
        limit = timeout if timeout is not None else self.config.command_timeout_s
        start = time.monotonic()
        try:
            proc = subprocess.Popen(self.ssh_args(script), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    stdin=subprocess.DEVNULL, text=True, bufsize=1,
                                    start_new_session=os.name == "posix")
        except FileNotFoundError as err:
            raise _no_ssh() from err
        stdout, stderr, timed_out = _pump(proc, on_line, limit + self.config.connect_timeout_s)
        if timed_out:
            raise self._timeout(limit)
        result = CommandResult(proc.returncode, stdout, stderr, _ms_since(start))
        self._raise_for_ssh_failure(result)
        return result

    def copy(self, files: Sequence[Path], remote_dir: str) -> None:
        self._check_identity()
        for f in files:
            if not f.is_file():
                raise TargetError(f"Cannot copy {f}: the file does not exist.",
                                  "Build the project first (make, or resmgr build).")
        start = time.monotonic()
        try:
            proc = subprocess.run(self.scp_args(files, remote_dir), capture_output=True, text=True,
                                  timeout=self.config.command_timeout_s + self.config.connect_timeout_s,
                                  stdin=subprocess.DEVNULL)
        except FileNotFoundError as err:
            raise TargetError("scp is not installed.", "Install the OpenSSH client (sudo apt install openssh-client).") from err
        except subprocess.TimeoutExpired as err:
            raise self._timeout(self.config.command_timeout_s) from err
        if proc.returncode != 0:
            known = self._classify(proc.stderr)
            if known is not None:
                raise known
            raise TargetError(f"Copying files to {remote_dir} on the target failed: {proc.stderr.strip()}",
                              "Check that 'remote_dir' in target.yaml is writable on the target.")

    # -- error handling -------------------------------------------------------

    def _check_identity(self) -> None:
        key = self.config.identity_path
        if not key.is_file():
            raise TargetAuthError(
                f"The ssh key {key} does not exist.",
                "Check 'identity_file' in target.yaml, or build the VM with scripts/qnx-vm/build-image.sh, "
                "which creates the key.",
            )

    def _timeout(self, limit: float) -> TargetTimeout:
        return TargetTimeout(
            f"The target did not finish within {limit:g} s.",
            "Raise 'command_timeout_s' in target.yaml if the target is just slow.",
        )

    def _raise_for_ssh_failure(self, result: CommandResult) -> None:
        """ssh exits with 255 for its own errors; any other code is the remote command's."""
        if result.returncode != 255:
            return
        known = self._classify(result.stderr)
        if known is not None:
            raise known
        c = self.config
        raise TargetError(f"ssh to {c.host}:{c.port} failed: {result.stderr.strip() or 'no details given'}",
                          "Check the settings in target.yaml.")

    def _classify(self, stderr: str) -> TargetError | None:
        """Recognise the common ssh/scp connection failures."""
        lowered = stderr.lower()
        c = self.config
        if "permission denied" in lowered or "too many authentication failures" in lowered:
            return TargetAuthError(
                f"The target at {c.host}:{c.port} refused the ssh key {c.identity_path} for user '{c.user}'.",
                "Check 'identity_file' and 'user' in target.yaml. The VM must be built with the matching "
                "public key (scripts/qnx-vm/build-image.sh does this).",
            )
        if "kex_exchange_identification" in lowered or "connection reset" in lowered \
                or "connection closed" in lowered:
            return TargetUnreachable(
                f"The target at {c.host}:{c.port} accepted the connection but ssh is not answering yet.",
                "If the VM has just started, wait a few seconds and try again.",
            )
        if any(s in lowered for s in ("connection refused", "timed out", "no route to host",
                                      "could not resolve", "network is unreachable", "name or service")):
            return TargetUnreachable(
                f"Cannot reach the target at {c.host}:{c.port}.",
                "Is the QNX VM running? Start it with scripts/qnx-vm/start-vm.sh, "
                "or check 'host' and 'port' in target.yaml.",
            )
        return None


def _no_ssh() -> TargetError:
    return TargetError("ssh is not installed.", "Install the OpenSSH client (sudo apt install openssh-client).")


def _ms_since(start: float) -> float:
    return round((time.monotonic() - start) * 1000, 1)


def _kill_group(proc: subprocess.Popen[str]) -> None:
    """Kill the process and anything it started, so no child keeps the output pipe open.

    Works when the process was started with start_new_session=True; otherwise
    only the process itself is killed.
    """
    try:
        if hasattr(os, "killpg") and os.getpgid(proc.pid) == proc.pid:
            os.killpg(proc.pid, signal.SIGKILL)
            return
    except (ProcessLookupError, PermissionError, OSError):
        pass
    proc.kill()


def _pump(proc: subprocess.Popen[str], on_line: Callable[[str], None], limit: float) -> tuple[str, str, bool]:
    """Feed stdout to `on_line` as it arrives; collect stderr; enforce a time limit.

    Start `proc` with start_new_session=True so a timeout can stop everything it spawned.
    """
    out_lines: list[str] = []
    err_chunks: list[str] = []
    timed_out = threading.Event()

    def read_err() -> None:
        assert proc.stderr is not None
        err_chunks.append(proc.stderr.read())

    def on_timeout() -> None:
        timed_out.set()
        _kill_group(proc)

    err_thread = threading.Thread(target=read_err, daemon=True)
    err_thread.start()
    timer = threading.Timer(limit, on_timeout)
    timer.start()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            out_lines.append(line)
            on_line(line.rstrip("\n"))
        proc.wait()
    except BaseException:
        _kill_group(proc)
        proc.wait()
        raise
    finally:
        timer.cancel()
        err_thread.join(timeout=5)
    return "".join(out_lines), "".join(err_chunks), timed_out.is_set()
