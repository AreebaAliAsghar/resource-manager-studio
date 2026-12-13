#!/usr/bin/env python3
"""Reliability check for ResMgr Studio against a real QNX target (spec §11).

Two parts:

1. Stress: run the full pipeline (`resmgr run`) on each example several times
   and confirm every run passes and nothing is left running on the target.
2. Fault drills: break things on purpose (a driver that crashes at start-up,
   one that segfaults mid-test, one that hangs, a compile error, an invalid
   spec, an unreachable target) and confirm each gives the documented exit
   code and a clear message, and still cleans up.

Usage, with the QNX VM running and the QNX environment sourced:

    source ~/qnx800/qnxsdp-env.sh
    python scripts/reliability_check.py              # 10 runs per example + all drills
    python scripts/reliability_check.py --runs 3     # quicker
    python scripts/reliability_check.py --no-faults  # stress only

Exits 0 only if everything behaved as specified.
"""

from __future__ import annotations

import argparse
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from resmgr_studio import pipeline as pipeline_module  # noqa: E402
from resmgr_studio.exit_codes import ExitCode  # noqa: E402
from resmgr_studio.generator import generate, write_project  # noqa: E402
from resmgr_studio.pipeline import Pipeline, PipelineResult, check_qnx_environment  # noqa: E402
from resmgr_studio.spec import load_spec  # noqa: E402
from resmgr_studio.target import SshTransport, TargetConfig, TargetError, TargetRunner, load_target_config  # noqa: E402

EXAMPLES = ("thermo", "doorlock", "led")
WRITE_VERIFY = "    int status = iofunc_write_verify(ctp, msg, ocb, NULL);\n"
CREATE_CHANNEL = "    dispatch_t *dpp = dispatch_create_channel(-1, DISPATCH_FLAG_NOLOCK);\n"
SET_THRESHOLD_SIZE_CHECK = "        if (!input_ok(ctp, msg, sizeof value)) {\n"  # thermo's only set command

GREEN, RED, DIM, BOLD, RESET = "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"
if not sys.stdout.isatty():
    GREEN = RED = DIM = BOLD = RESET = ""


def ok(flag: bool) -> str:
    return f"{GREEN}✓{RESET}" if flag else f"{RED}✗{RESET}"


def stray_drivers(runner: TargetRunner) -> int:
    """Count *_resmgr processes on the target."""
    result = runner.transport.run("pidin -f n | grep -c _resmgr")
    return int((result.stdout.split() or ["0"])[0])


# --------------------------------------------------------------------------
# Part 1: stress
# --------------------------------------------------------------------------


def stress(runner: TargetRunner, runs: int, out: Path) -> bool:
    print(f"{BOLD}Stress: {runs} × resmgr run on each example{RESET}")
    print(f"  {'example':<10} {'passed':>8} {'checks':>7} {'median':>8} {'slowest':>8} {'left running':>13}")
    all_good = True
    for name in EXAMPLES:
        spec = REPO / "examples" / f"{name}.yaml"
        passes, times, checks, worst_stray = 0, [], 0, 0
        for _ in range(runs):
            began = time.monotonic()
            result = Pipeline(spec, "run", output_dir=out, target_config=runner.config).run()
            times.append(time.monotonic() - began)
            if result.ok:
                passes += 1
            else:
                print(f"    {RED}run failed at {result.failed_stage}: {result.error}{RESET}")
            if result.report is not None:
                checks = len(result.report.checks)
            worst_stray = max(worst_stray, stray_drivers(runner))
        good = passes == runs and worst_stray == 0 and max(times) < 60
        all_good &= good
        print(f"  {ok(good)} {name:<8} {passes:>4}/{runs:<3} {checks:>7} {statistics.median(times):>7.1f}s "
              f"{max(times):>7.1f}s {worst_stray:>13}")
    return all_good


# --------------------------------------------------------------------------
# Part 2: fault drills
# --------------------------------------------------------------------------


@dataclass
class Drill:
    title: str
    expect_exit: ExitCode
    expect_text: str
    run: Callable[[], PipelineResult]
    # Extra condition on the result; returns a problem description, or "" if all is well.
    verify: Callable[[PipelineResult], str] | None = None


def only_failure(check: str, expected: str, actual: str) -> Callable[[PipelineResult], str]:
    """The named check, and nothing else, must fail with exactly this expected/actual pair."""
    def verify(result: PipelineResult) -> str:
        r = result.report
        if r is None:
            return "no test report"
        bad = [c for c in r.checks if c.status != "pass"]
        if [c.check for c in bad] != [check]:
            return f"wanted only {check} to fail; got {[c.check for c in bad]}"
        if (bad[0].expected, bad[0].actual) != (expected, actual):
            return f"wanted {expected!r} → {actual!r}; got {bad[0].expected!r} → {bad[0].actual!r}"
        return ""
    return verify


def crash_then_skips(check: str) -> Callable[[PipelineResult], str]:
    """Checks before the crash pass, the crashing check fails, and every later one is skipped."""
    def verify(result: PipelineResult) -> str:
        r = result.report
        if r is None or not r.complete:
            return "the test client did not finish its report"
        names = [c.check for c in r.checks]
        if check not in names:
            return f"{check} was not run"
        at = names.index(check)
        before, crashed, after = r.checks[:at], r.checks[at], r.checks[at + 1:]
        if any(c.status != "pass" for c in before):
            return f"an earlier check failed: {[c.check for c in before if c.status != 'pass']}"
        if crashed.status != "fail" or "stopped running" not in crashed.detail:
            return f"{check} was not marked as where the driver stopped: {crashed.detail!r}"
        if not after or any(c.status != "skip" for c in after):
            return "the checks after the crash were not all skipped"
        return ""
    return verify


def _sabotaged_build(out: Path, old: str, new: str) -> Path:
    """Generate thermo, apply a change to the driver source, and build it with qcc."""
    spec_path = REPO / "examples" / "thermo.yaml"
    project = out / "thermo"
    write_project(generate(load_spec(spec_path), spec_path.read_text(encoding="utf-8")), project)
    src = project / "src" / "thermo_resmgr.c"
    text = src.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise RuntimeError("the drill's injection point was not found in the generated code")
    src.write_text(text.replace(old, new), encoding="utf-8")
    subprocess.run(["make", "-s"], cwd=project, check=True, capture_output=True)
    return spec_path


def drills(runner: TargetRunner, root: Path) -> list[Drill]:
    config = runner.config
    thermo = REPO / "examples" / "thermo.yaml"

    def test_faulty(name: str, old: str, new: str) -> Callable[[], PipelineResult]:
        def go() -> PipelineResult:
            out = root / name
            spec = _sabotaged_build(out, old, new)
            return Pipeline(spec, "test", output_dir=out, target_config=config).run()
        return go

    def compile_error() -> PipelineResult:
        real = pipeline_module.generate

        def broken(spec, text=None):
            files = real(spec, text)
            key = next(k for k in files if k.endswith("_resmgr.c"))
            files[key] = files[key].replace(WRITE_VERIFY, WRITE_VERIFY + "    this is not C;\n")
            return files

        pipeline_module.generate = broken
        try:
            return Pipeline(thermo, "run", output_dir=root / "compile", target_config=config).run()
        finally:
            pipeline_module.generate = real

    def invalid_spec() -> PipelineResult:
        bad = root / "bad.yaml"
        bad.write_text("name: Thermo\npath: /dev/thermo\n", encoding="utf-8")
        return Pipeline(bad, "run", output_dir=root / "invalid", target_config=config).run()

    def unreachable() -> PipelineResult:
        nowhere = TargetConfig(**{**config.model_dump(), "port": 2299})
        return Pipeline(thermo, "run", output_dir=root / "unreachable", target_config=nowhere).run()

    return [
        Drill("driver crashes at start-up", ExitCode.TESTS_FAILED, "exited with status 1 before registering",
              test_faulty("startup", CREATE_CHANNEL,
                          '    fprintf(stderr, "[thermo] cannot read calibration file\\n");\n'
                          "    return EXIT_FAILURE;\n" + CREATE_CHANNEL)),
        Drill("driver segfaults mid-test", ExitCode.TESTS_FAILED, "crashed with SIGSEGV",
              test_faulty("segfault", WRITE_VERIFY,
                          WRITE_VERIFY + "    if (msg->i.nbytes > 2) { volatile int *p = NULL; *p = 1; }\n")),
        Drill("driver hangs in a handler", ExitCode.TESTS_FAILED, "stopped answering after 'read_eof'",
              test_faulty("hang", WRITE_VERIFY,
                          WRITE_VERIFY + "    if (msg->i.nbytes > 2) { for (;;) { sleep(1); } }\n")),
        Drill("range off by one", ExitCode.TESTS_FAILED, "",
              test_faulty("range", "n > THERMO_TEMPERATURE_MAX", "n > THERMO_TEMPERATURE_MAX + 1"),
              only_failure("write_above_max", "EINVAL; 125", "EOK; 126")),
        Drill("crash on a short payload", ExitCode.TESTS_FAILED, "robust_short_SET_THRESHOLD: the driver crashed",
              test_faulty("short", SET_THRESHOLD_SIZE_CHECK,
                          "        if (msg->i.nbytes < sizeof value) { volatile int *p = NULL; *p = 1; }\n"
                          + SET_THRESHOLD_SIZE_CHECK),
              crash_then_skips("robust_short_SET_THRESHOLD")),
        Drill("template produces bad C", ExitCode.BUILD_FAILED, "error: unknown type name 'this'", compile_error),
        Drill("invalid spec", ExitCode.INVALID_SPEC, "has 3 problems", invalid_spec),
        Drill("target unreachable", ExitCode.TARGET_ERROR, "Cannot reach the target", unreachable),
    ]


def run_drills(runner: TargetRunner) -> bool:
    print(f"\n{BOLD}Fault drills{RESET}")
    all_good = True
    with tempfile.TemporaryDirectory() as tmp:
        for drill in drills(runner, Path(tmp)):
            began = time.monotonic()
            result = drill.run()
            took = time.monotonic() - began
            said = " ".join(filter(None, [result.error, result.driver_exit]))
            stray = stray_drivers(runner)
            problem = drill.verify(result) if drill.verify else ""
            good = (result.exit_code == drill.expect_exit and drill.expect_text in said and stray == 0
                    and not problem)
            all_good &= good
            print(f"  {ok(good)} {drill.title:<28} exit {int(result.exit_code)} "
                  f"(want {int(drill.expect_exit)})  {took:5.1f}s  left running: {stray}")
            if said:
                print(f"      {DIM}{said}{RESET}")
            if problem:
                print(f"      {RED}{problem}{RESET}")
            elif drill.verify and result.report is not None:
                bad = [c for c in result.report.checks if c.status == "fail"]
                skipped = sum(1 for c in result.report.checks if c.status == "skip")
                for c in bad:
                    print(f"      {DIM}{c.check} [{c.contract}]: expected {c.expected!r}, got {c.actual!r}{RESET}")
                if skipped:
                    print(f"      {DIM}{skipped} later checks skipped: driver not running{RESET}")
    return all_good


# --------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=10, help="runs per example (default 10)")
    parser.add_argument("--no-faults", action="store_true", help="skip the fault drills")
    parser.add_argument("--config", type=Path, default=None, help="target settings file")
    args = parser.parse_args()

    problem = check_qnx_environment()
    if problem:
        print(f"{RED}✗{RESET} {problem} Run: source ~/qnx800/qnxsdp-env.sh")
        return 2
    config = load_target_config(args.config)
    runner = TargetRunner(config, SshTransport(config))
    try:
        info = runner.check()
    except TargetError as err:
        print(f"{RED}✗{RESET} {err.message}\n  {err.hint}")
        return 2
    print(f"Target: {info.hostname} ({info.system} {info.release}, {info.arch}) at {config.address}\n")

    began = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        good = stress(runner, args.runs, Path(tmp))
    if not args.no_faults:
        good &= run_drills(runner)
    took = time.monotonic() - began
    verdict = f"{GREEN}{BOLD}ALL GOOD{RESET}" if good else f"{RED}{BOLD}PROBLEMS FOUND{RESET}"
    print(f"\n{verdict} in {took:.0f} s")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
