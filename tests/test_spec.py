"""Tests for device spec loading and validation (spec §2)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable

import pytest

from resmgr_studio.spec import SpecError, load_spec, load_spec_text, validate_data
from resmgr_studio.spec.format import FormatError, Literal, Placeholder, parse_format
from resmgr_studio.spec.schema import DEFAULT_OUTPUT, render
from resmgr_studio.spec.validate import parse_yaml

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
STARTERS = ROOT / "resmgr_studio" / "spec" / "starters"
EXAMPLE_NAMES = ["thermo", "doorlock", "led"]


def thermo() -> dict[str, Any]:
    return parse_yaml((EXAMPLES / "thermo.yaml").read_text(encoding="utf-8"))


def led() -> dict[str, Any]:
    return parse_yaml((EXAMPLES / "led.yaml").read_text(encoding="utf-8"))


def issues_for(data: dict[str, Any]) -> list[tuple[str, str]]:
    with pytest.raises(SpecError) as exc:
        validate_data(data)
    return [(i.path, i.message) for i in exc.value.issues]


# --------------------------------------------------------------------------
# Valid specs
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_examples_are_valid(name: str) -> None:
    spec = load_spec(EXAMPLES / f"{name}.yaml")
    assert spec.name == name
    assert spec.path == f"/dev/{name}"


@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_starters_match_examples(name: str) -> None:
    assert (STARTERS / f"{name}.yaml").read_text("utf-8") == (EXAMPLES / f"{name}.yaml").read_text("utf-8")


def test_blank_starter_is_valid() -> None:
    load_spec(STARTERS / "blank.yaml")


def test_on_off_enum_values_stay_strings() -> None:
    data = thermo()
    data["state"].append({"name": "fan", "type": "enum", "values": ["off", "on"], "initial": "off"})
    text = (EXAMPLES / "thermo.yaml").read_text("utf-8").replace(
        "state:\n", "state:\n  - name: fan\n    type: enum\n    values: [off, on]\n    initial: off\n", 1
    )
    spec = load_spec_text(text)
    assert spec.field("fan").values == ["off", "on"]  # type: ignore[union-attr]


def test_read_only_device() -> None:
    data = thermo()
    del data["write"]
    spec = validate_data(data)
    assert spec.is_read_only


def test_led_covers_every_type() -> None:
    spec = validate_data(led())
    assert {f.type for f in spec.state} == {"bool", "uint32", "enum", "string"}


def test_schema_file_is_up_to_date() -> None:
    assert DEFAULT_OUTPUT.read_text("utf-8") == render(), "Run: python -m resmgr_studio.spec.schema"
    schema = json.loads(render())
    assert schema["properties"]["name"]["pattern"]


# --------------------------------------------------------------------------
# Invalid specs: each case is (description, mutation, expected path, text in message)
# --------------------------------------------------------------------------

Mutation = Callable[[dict[str, Any]], None]


def _set(path: list[Any], value: Any) -> Mutation:
    def apply(d: dict[str, Any]) -> None:
        target = d
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return apply


INVALID_CASES: list[tuple[str, Mutation, str, str]] = [
    ("bad device name", _set(["name"], "Thermo-1"), "name", "lowercase"),
    ("path outside /dev", _set(["path"], "/tmp/thermo"), "path", "under /dev/"),
    ("unquoted octal permissions", _set(["permissions"], 438), "permissions", "quoted string"),
    ("invalid permissions", _set(["permissions"], "0999"), "permissions", "octal"),
    ("unknown top-level key", lambda d: d.update({"comands": []}), "comands", "Did you mean 'commands'"),
    ("missing read section", lambda d: d.pop("read"), "read", "required"),
    ("unknown state type", _set(["state", 0, "type"], "int64"), "state[0].type", "Supported"),
    ("C keyword as field name", _set(["state", 1, "name"], "int"), "state[1].name", "reserved word"),
    ("duplicate field name", _set(["state", 1, "name"], "temperature"), "state[1].name", "already used"),
    ("int32 out of range", _set(["state", 0, "initial"], 2**31), "state[0].initial", "out of range"),
    ("wrong initial type", _set(["state", 0, "initial"], "warm"), "state[0].initial", "whole number"),
    ("unknown placeholder", _set(["read", "format"], "{temprature}\n"), "read.format", "Did you mean 'temperature'"),
    ("format without fields", _set(["read", "format"], "hello\n"), "read.format", "at least one state field"),
    ("unbalanced brace", _set(["read", "format"], "{temperature\n"), "read.format", "unclosed"),
    ("write target missing", _set(["write", "target"], "temp"), "write.target", "not a state field"),
    ("command field typo", _set(["commands", 1, "field"], "treshold"), "commands[1].field", "Did you mean 'threshold'"),
    ("bad command name", _set(["commands", 0, "name"], "getTemperature"), "commands[0].name", "UPPER_SNAKE"),
    ("duplicate command", _set(["commands", 2, "name"], "GET_TEMPERATURE"), "commands[2].name", "already used"),
    ("unknown command kind", _set(["commands", 0, "kind"], "gett"), "commands[0].kind", "Did you mean 'get'"),
    ("value on a get command", _set(["commands", 0, "value"], 5), "commands[0].value", "only used by action"),
    ("action without value", _set(["commands", 0, "kind"], "action"), "commands[0].value", "needs the value"),
    ("too many state fields", lambda d: d.update(
        state=[{"name": f"f{i}", "type": "int32", "initial": 0} for i in range(9)],
        read={"format": "{f0}\n"}, write=None, commands=[]),
     "state", "between 1 and 8"),
    ("enum value not allowed", lambda d: d["state"].append(
        {"name": "mode", "type": "enum", "values": ["a", "b"], "initial": "c"}), "state[2].initial", "not one of"),
    ("enum with one value", lambda d: d["state"].append(
        {"name": "mode", "type": "enum", "values": ["only"], "initial": "only"}), "state[2].values", "between 2 and 8"),
    ("values on non-enum", _set(["state", 0, "values"], ["a", "b"]), "state[0].values", "only used by enum"),
    ("string too long", lambda d: d["state"].append(
        {"name": "label", "type": "string", "max_length": 4, "initial": "too long"}), "state[2].initial", "max_length"),
    ("read output over 256 bytes", lambda d: (
        d["state"].append({"name": "label", "type": "string", "max_length": 128, "initial": ""}),
        d["read"].update(format="{label} {label} {temperature}\n")), "read.format", "limit is 256"),
    ("unknown state key", _set(["state", 0, "intial"], 3), "state[0].intial", "Did you mean 'initial'"),
]


@pytest.mark.parametrize(
    "mutate,path,text", [c[1:] for c in INVALID_CASES], ids=[c[0] for c in INVALID_CASES]
)
def test_invalid_spec_is_rejected(mutate: Mutation, path: str, text: str) -> None:
    data = copy.deepcopy(thermo())
    mutate(data)
    issues = issues_for(data)
    assert any(p == path and text in m for p, m in issues), f"expected {path!r} ~ {text!r}, got {issues}"


def test_there_are_at_least_fifteen_invalid_cases() -> None:
    assert len(INVALID_CASES) >= 15


def test_all_problems_reported_together() -> None:
    data = thermo()
    data["name"] = "Bad Name"
    data["path"] = "thermo"
    data["commands"][0]["field"] = "nope"
    paths = {p for p, _ in issues_for(data)}
    assert {"name", "path", "commands[0].field"} <= paths


def test_unknown_key_does_not_hide_other_problems() -> None:
    data = thermo()
    data["comands"] = []
    data["state"][0]["type"] = "int64"
    paths = {p for p, _ in issues_for(data)}
    assert {"comands", "state[0].type"} <= paths


def test_yaml_syntax_error_reports_line() -> None:
    with pytest.raises(SpecError) as exc:
        load_spec_text("name: thermo\nstate: [\n")
    assert "line" in exc.value.issues[0].message


def test_top_level_must_be_mapping() -> None:
    with pytest.raises(SpecError) as exc:
        load_spec_text("- just\n- a list\n")
    assert "mapping" in exc.value.issues[0].message


def test_missing_file() -> None:
    with pytest.raises(SpecError) as exc:
        load_spec(ROOT / "does-not-exist.yaml")
    assert "not found" in exc.value.issues[0].message


# --------------------------------------------------------------------------
# read.format parser
# --------------------------------------------------------------------------


def test_parse_format_segments() -> None:
    assert parse_format("t={temp} {{ok}}\n") == [
        Literal("t="),
        Placeholder("temp"),
        Literal(" {ok}\n"),
    ]


@pytest.mark.parametrize("bad", ["{", "}", "{Temp}", "{a b}", "{}"])
def test_parse_format_rejects(bad: str) -> None:
    with pytest.raises(FormatError):
        parse_format(bad)
