"""Tests for the verification client and its output parser (spec §4).

The end-to-end tests build each generated driver and test client against the
host emulator in tests/qnx_emulator/, run them together, and parse the
result. Sabotage tests break the generated driver on purpose and confirm the
matching check fails, so a broken driver can never look like a pass.

This is a host-side development aid. The real verification runs on QNX 8.0.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from resmgr_studio.generator import generate, write_project
from resmgr_studio.generator.checks import plan_checks
from resmgr_studio.generator.context import build_context
from resmgr_studio.spec import load_spec, validate_data
from resmgr_studio.verify import CheckResult, parse_line, parse_output

from test_generator import VARIANTS

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
STUBS = Path(__file__).parent / "qnx_stubs"
EMULATOR = Path(__file__).parent / "qnx_emulator" / "emulator.c"
GCC = shutil.which("gcc")
WRAP = "-Wl,--wrap=open,--wrap=read,--wrap=write,--wrap=close,--wrap=stat"
CFLAGS = ["-std=gnu11", "-Wall", "-Wextra", "-Werror", "-O0", "-pthread", f"-I{STUBS}"]

needs_gcc = pytest.mark.skipif(GCC is None, reason="gcc not installed")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def build_and_run(project: Path, name: str, sabotage: tuple[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Compile driver + test client + emulator into one program and run it."""
    driver = project / "src" / f"{name}_resmgr.c"
    if sabotage is not None:
        old, new = sabotage
        source = driver.read_text()
        assert old in source, f"sabotage target not found: {old!r}"
        driver.write_text(source.replace(old, new, 1))
    inc = f"-I{project / 'src'}"
    objs = []
    for src, main_name, out in [
        (driver, "driver_main", "driver.o"),
        (project / "test" / f"{name}_test.c", "test_main", "test.o"),
    ]:
        subprocess.run([GCC, *CFLAGS, inc, f"-Dmain={main_name}", "-c", str(src), "-o", str(project / out)],
                       check=True, capture_output=True, text=True)
        objs.append(str(project / out))
    subprocess.run([GCC, "-std=gnu11", "-O0", "-pthread", f"-I{STUBS}", "-c", str(EMULATOR),
                    "-o", str(project / "emu.o")], check=True, capture_output=True, text=True)
    exe = project / "run"
    subprocess.run([GCC, "-pthread", WRAP, *objs, str(project / "emu.o"), "-o", str(exe)],
                   check=True, capture_output=True, text=True)
    return subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)


def generated(tmp_path: Path, name: str) -> Path:
    spec = load_spec(EXAMPLES / f"{name}.yaml")
    write_project(generate(spec), tmp_path)
    return tmp_path


# --------------------------------------------------------------------------
# End to end against the emulator
# --------------------------------------------------------------------------

EXPECTED_COUNTS = {"thermo": 12, "doorlock": 11, "led": 17}


@needs_gcc
@pytest.mark.parametrize("name", sorted(EXPECTED_COUNTS))
def test_examples_pass_every_check(name: str, tmp_path: Path) -> None:
    result = build_and_run(generated(tmp_path, name), name)
    report = parse_output(result.stdout.splitlines())
    assert result.returncode == 0, result.stdout + result.stderr
    assert report.ok, [c for c in report.failures]
    assert report.passed_count == EXPECTED_COUNTS[name]


@needs_gcc
@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_variants_pass_every_check(variant: str, tmp_path: Path) -> None:
    spec = validate_data(VARIANTS[variant])
    write_project(generate(spec), tmp_path)
    result = build_and_run(tmp_path, spec.name)
    report = parse_output(result.stdout.splitlines())
    assert report.ok, [c for c in report.failures] or result.stderr


# Each case breaks one part of a generated driver; the named check must fail.
SABOTAGE = [
    ("thermo", ("state.temperature = (int32_t)n;", "state.temperature = (int32_t)n + 1;"), "write_valid_1"),
    ("thermo", ("if (*value == '\\0' || *end != '\\0' || errno != 0", "if (*value == '\\0' || errno != 0"),
     "write_invalid"),
    ("thermo", ("int32_t value = state.temperature;", "int32_t value = state.temperature + 1;"),
     "devctl_get_GET_TEMPERATURE"),
    ("thermo", ("    if (ocb->offset >= 0 && (uint64_t)ocb->offset < total) {",
                "    ocb->offset = 0;\n    if (ocb->offset >= 0 && (uint64_t)ocb->offset < total) {"), "read_eof"),
    ("doorlock", ("state.lock_state = DOORLOCK_LOCK_STATE_LOCKED;", "state.lock_state = DOORLOCK_LOCK_STATE_UNLOCKED;"),
     "devctl_action_LOCK"),
    ("led", ("if (value >= LED_MODE_COUNT) {", "if (value > 99) {"), "devctl_set_SET_MODE_invalid"),
    ("led", ("    default:\n        return ENOSYS;", "    default:\n        return EOK;"), "devctl_unknown"),
]


@needs_gcc
@pytest.mark.parametrize("name,sabotage,check", SABOTAGE, ids=[c[2] for c in SABOTAGE])
def test_broken_driver_is_caught(name: str, sabotage: tuple[str, str], check: str, tmp_path: Path) -> None:
    result = build_and_run(generated(tmp_path, name), name, sabotage)
    report = parse_output(result.stdout.splitlines())
    assert result.returncode != 0
    assert not report.ok
    failed = {c.check for c in report.failures}
    assert check in failed, f"expected {check} to fail; failures were {sorted(failed)}"
    detail = next(c for c in report.failures if c.check == check)
    assert detail.expected != detail.actual or detail.detail


# --------------------------------------------------------------------------
# Check planning
# --------------------------------------------------------------------------


def test_thermo_check_plan() -> None:
    d = build_context(load_spec(EXAMPLES / "thermo.yaml"))
    names = [c.name for c in plan_checks(d)]
    assert names == [
        "path_exists", "open_rdwr", "read_initial", "read_eof",
        "write_valid_1", "write_valid_2", "write_valid_3", "write_invalid",
        "devctl_get_GET_TEMPERATURE", "devctl_set_SET_THRESHOLD", "devctl_get_GET_THRESHOLD",
        "devctl_unknown",
    ]


def test_expected_values_follow_state() -> None:
    d = build_context(load_spec(EXAMPLES / "thermo.yaml"))
    checks = {c.name: c for c in plan_checks(d)}
    assert checks["read_initial"].expected == "22\n"
    assert checks["write_valid_3"].expected == "1234\n"
    assert checks["write_invalid"].expected == "1234\n"  # unchanged after a rejected write
    assert checks["devctl_get_GET_TEMPERATURE"].expected == "1234"
    assert checks["devctl_get_GET_THRESHOLD"].expected == "4242"


def test_read_only_device_gets_erofs_check() -> None:
    spec = load_spec(EXAMPLES / "thermo.yaml")
    data = spec.model_dump(mode="json")
    data["write"] = None
    names = [c.name for c in plan_checks(build_context(validate_data(data)))]
    assert "write_readonly" in names and "write_invalid" not in names


# --------------------------------------------------------------------------
# Output parser
# --------------------------------------------------------------------------

GOOD = [
    '{"check":"read_initial","status":"pass","expected":"22\\n","actual":"22\\n","detail":"","ms":0.2}',
    '{"check":"write_invalid","status":"pass","expected":"22\\n","actual":"22\\n","detail":"","ms":0.3}',
    '{"summary":{"passed":2,"failed":0,"skipped":0}}',
]


def test_parse_line_check() -> None:
    result = parse_line(GOOD[0])
    assert isinstance(result, CheckResult)
    assert result.passed and result.expected == "22\n"


def test_parse_good_run() -> None:
    report = parse_output(GOOD)
    assert report.ok and report.complete and report.consistent
    assert report.passed_count == 2


def test_driver_log_lines_are_kept_as_stray() -> None:
    report = parse_output(["[thermo] write -> 25", *GOOD])
    assert report.ok
    assert report.stray_lines == ["[thermo] write -> 25"]


def test_missing_summary_is_not_ok() -> None:
    report = parse_output(GOOD[:2] + ["Segmentation fault"])
    assert not report.complete and not report.ok
    assert "Segmentation fault" in report.stray_lines


def test_failure_is_not_ok() -> None:
    lines = [GOOD[0].replace('"pass"', '"fail"'), GOOD[1], '{"summary":{"passed":1,"failed":1,"skipped":0}}']
    report = parse_output(lines)
    assert not report.ok and report.failed_count == 1
    assert report.failures[0].check == "read_initial"


def test_inconsistent_summary_is_not_ok() -> None:
    report = parse_output(GOOD[:2] + ['{"summary":{"passed":5,"failed":0,"skipped":0}}'])
    assert report.complete and not report.consistent and not report.ok


def test_empty_output_is_not_ok() -> None:
    assert not parse_output([]).ok
    assert not parse_output(['{"summary":{"passed":0,"failed":0,"skipped":0}}']).ok
