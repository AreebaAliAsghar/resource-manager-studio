"""Tests for the code generator (spec §3).

Golden files live in tests/golden/<name>/. After an intended template change,
refresh them with:

    UPDATE_GOLDEN=1 pytest tests/test_generator.py
"""

from __future__ import annotations

import copy
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from resmgr_studio.cli import app
from resmgr_studio.generator import generate, write_project
from resmgr_studio.generator.context import build_context, c_string
from resmgr_studio.spec import load_spec, validate_data
from resmgr_studio.spec.validate import parse_yaml

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
GOLDEN = Path(__file__).parent / "golden"
STUBS = Path(__file__).parent / "qnx_stubs"
EXAMPLE_NAMES = ["thermo", "doorlock", "led"]
GCC = shutil.which("gcc")


def example(name: str) -> tuple[Any, str]:
    path = EXAMPLES / f"{name}.yaml"
    return load_spec(path), path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# Golden files and determinism
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_matches_golden_files(name: str) -> None:
    spec, text = example(name)
    files = generate(spec, text)
    golden_dir = GOLDEN / name
    if os.environ.get("UPDATE_GOLDEN"):
        shutil.rmtree(golden_dir, ignore_errors=True)
        write_project(files, golden_dir)
    expected = {
        p.relative_to(golden_dir).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(golden_dir.rglob("*"))
        if p.is_file()
    }
    assert sorted(files) == sorted(expected), "file list changed; run UPDATE_GOLDEN=1 pytest"
    for rel, content in files.items():
        assert content == expected[rel], f"{name}/{rel} differs from golden; run UPDATE_GOLDEN=1 pytest"


@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_output_is_deterministic(name: str) -> None:
    spec, text = example(name)
    assert generate(spec, text) == generate(spec, text)


def test_project_layout() -> None:
    spec, text = example("thermo")
    assert sorted(generate(spec, text)) == [
        "Makefile",
        "README.md",
        "spec.yaml",
        "src/thermo_devctl.h",
        "src/thermo_resmgr.c",
        "test/thermo_test.c",
    ]


def test_spec_copy_is_original_text() -> None:
    spec, text = example("led")
    assert generate(spec, text)["spec.yaml"] == text


def test_spec_copy_without_text_round_trips() -> None:
    spec, _ = example("led")
    regenerated = generate(spec)["spec.yaml"]
    assert validate_data(parse_yaml(regenerated)) == spec


def test_write_project_uses_unix_line_endings(tmp_path: Path) -> None:
    spec, text = example("thermo")
    for path in write_project(generate(spec, text), tmp_path):
        assert b"\r\n" not in path.read_bytes()


# --------------------------------------------------------------------------
# Context: names, escaping, read format
# --------------------------------------------------------------------------


def test_c_string_escaping() -> None:
    assert c_string('a"b\\c\nd\te?') == 'a\\"b\\\\c\\nd\\te\\?'


def test_led_read_format_expression() -> None:
    spec, _ = example("led")
    d = build_context(spec)
    assert d.read_format_c == '"power=%s brightness=%" PRIu32 " mode=%s label=%s\\n"'
    assert d.read_args == [
        'state.power ? "true" : "false"',
        "state.brightness",
        "led_mode_names[state.mode]",
        "state.label",
    ]


def test_percent_in_format_is_escaped() -> None:
    spec, _ = example("thermo")
    data = spec.model_dump(mode="json")
    data["read"]["format"] = "{temperature}%\n"
    d = build_context(validate_data(data))
    assert d.read_format_c == '"%" PRId32 "%%\\n"'


def test_command_codes_are_numbered_in_order() -> None:
    spec, _ = example("led")
    d = build_context(spec)
    assert [(c.macro, c.number) for c in d.commands][:2] == [("LED_DCMD_TURN_ON", 1), ("LED_DCMD_TURN_OFF", 2)]


def test_int32_minimum_initialiser() -> None:
    spec, _ = example("thermo")
    data = spec.model_dump(mode="json")
    data["state"][0]["initial"] = -(2**31)
    data["state"][0]["min"] = None
    d = build_context(validate_data(data))
    assert d.fields[0].initial_c == "(-2147483647 - 1)"


def test_range_constants_and_checks() -> None:
    spec, text = example("thermo")
    files = generate(spec, text)
    header, driver = files["src/thermo_devctl.h"], files["src/thermo_resmgr.c"]
    assert "#define THERMO_TEMPERATURE_MIN (-40)" in header
    assert "#define THERMO_THRESHOLD_MAX 125" in header
    assert "n < THERMO_TEMPERATURE_MIN || n > THERMO_TEMPERATURE_MAX" in driver
    assert "value < THERMO_THRESHOLD_MIN || value > THERMO_THRESHOLD_MAX" in driver


def test_bound_equal_to_type_limit_emits_no_comparison() -> None:
    """A uint32 min of 0 can never be broken, so no (always false) comparison is generated."""
    spec, _ = example("led")
    data = spec.model_dump(mode="json")
    bright = next(f for f in data["state"] if f["name"] == "brightness")
    bright["min"], bright["max"] = 0, 100
    d = build_context(validate_data(data))
    f = next(f for f in d.fields if f.name == "brightness")
    assert f.out_of_range("n") == "n > LED_BRIGHTNESS_MAX"


def test_generated_header_has_all_command_macros() -> None:
    spec, text = example("led")
    header = generate(spec, text)["src/led_devctl.h"]
    for cmd in spec.commands:
        assert f"#define LED_DCMD_{cmd.name} " in header


def test_read_only_device_returns_erofs() -> None:
    spec, _ = example("thermo")
    data = spec.model_dump(mode="json")
    data["write"] = None
    source = generate(validate_data(data))["src/thermo_resmgr.c"]
    assert "return EROFS;" in source
    assert "store_written_value" not in source


# --------------------------------------------------------------------------
# Host compile check: every template branch must build warning-free.
# Uses stand-in QNX headers (tests/qnx_stubs), so it checks C syntax and
# warnings only. The real check is qcc on QNX (implementation plan, step 5).
# --------------------------------------------------------------------------


def _variants() -> dict[str, dict[str, Any]]:
    base = parse_yaml((EXAMPLES / "thermo.yaml").read_text(encoding="utf-8"))
    led = parse_yaml((EXAMPLES / "led.yaml").read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}

    ro = copy.deepcopy(base)
    ro["write"] = None
    out["readonly"] = ro

    no_cmds = copy.deepcopy(base)
    no_cmds["commands"] = []
    out["nocommands"] = no_cmds

    for target in ("power", "brightness", "mode", "label"):  # bool, uint32, enum, string writes
        v = copy.deepcopy(led)
        v["name"] = f"led_{target}"
        v["path"] = f"/dev/led_{target}"
        v["write"] = {"target": target}
        out[f"write_{target}"] = v

    text_action = copy.deepcopy(led)
    text_action["name"] = "led_reset"
    text_action["commands"].append({"name": "RESET_LABEL", "kind": "action", "field": "label", "value": "idle"})
    out["text_action"] = text_action
    return out


VARIANTS = _variants()


def _compile(source_dir: Path, name: str) -> subprocess.CompletedProcess[str]:
    """Compile the driver and the test client; return the first failure, if any."""
    result = None
    for source in (source_dir / "src" / f"{name}_resmgr.c", source_dir / "test" / f"{name}_test.c"):
        result = subprocess.run(
            [GCC or "gcc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-c", "-o", os.devnull,
             f"-I{STUBS}", f"-I{source_dir / 'src'}", str(source)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return result
    assert result is not None
    return result


@pytest.mark.skipif(GCC is None, reason="gcc not installed")
@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_examples_compile_warning_free(name: str, tmp_path: Path) -> None:
    spec, text = example(name)
    write_project(generate(spec, text), tmp_path)
    result = _compile(tmp_path, name)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(GCC is None, reason="gcc not installed")
@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_template_variants_compile_warning_free(variant: str, tmp_path: Path) -> None:
    spec = validate_data(VARIANTS[variant])
    write_project(generate(spec), tmp_path)
    result = _compile(tmp_path, spec.name)
    assert result.returncode == 0, result.stderr


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def test_cli_generate_writes_project(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["generate", str(EXAMPLES / "doorlock.yaml"), "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "doorlock" / "src" / "doorlock_resmgr.c").is_file()
    assert (tmp_path / "doorlock" / "Makefile").is_file()


def test_cli_generate_invalid_spec_exits_2(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("name: x\n")
    result = CliRunner().invoke(app, ["generate", str(bad), "-o", str(tmp_path)])
    assert result.exit_code == 2
