"""Tests for mapping checks back to the contract, and the coverage map (spec §4.3)."""

from __future__ import annotations

from pathlib import Path

from resmgr_studio.contract import coverage, coverage_summary, line_for, term_lines, with_lines
from resmgr_studio.generator.checks import plan_checks
from resmgr_studio.generator.context import build_context
from resmgr_studio.spec import load_spec, validate_data
from resmgr_studio.spec.validate import parse_yaml
from resmgr_studio.verify import CheckResult

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def thermo() -> tuple[str, object]:
    text = (EXAMPLES / "thermo.yaml").read_text(encoding="utf-8")
    return text, load_spec(EXAMPLES / "thermo.yaml")


def results(spec, status: str = "pass", overrides: dict[str, str] | None = None) -> list[CheckResult]:
    overrides = overrides or {}
    return [CheckResult(c.name, overrides.get(c.name, status), group=c.group, contract=c.contract)
            for c in plan_checks(build_context(spec))]


def test_term_lines_point_at_the_yaml() -> None:
    text, _ = thermo()
    lines = term_lines(text)
    source = text.splitlines()
    assert "max: 125" in source[lines["state[0].max"] - 1]
    assert "SET_THRESHOLD" in source[lines["commands[1]"] - 1]
    assert "concurrent_clients" in source[lines["robustness.concurrent_clients"] - 1]


def test_default_terms_fall_back_to_the_parent() -> None:
    text, _ = thermo()
    lines = term_lines(text)
    # short_payloads is not written in thermo.yaml, so it points at the robustness section.
    assert line_for("robustness.short_payloads", lines) == lines["robustness"]
    assert line_for("nothing.here", lines) is None


def test_with_lines_fills_in_contract_line() -> None:
    text, spec = thermo()
    checks = with_lines(results(spec), text)
    above = next(c for c in checks if c.check == "write_above_max")
    assert above.contract == "state[0].max" and above.contract_line == term_lines(text)["state[0].max"]


def test_all_pass_verifies_every_promise() -> None:
    text, spec = thermo()
    items = coverage(spec, text, results(spec))
    summary = coverage_summary(items)
    assert summary["failed"] == 0 and summary["skipped"] == 0
    assert summary["verified"] == len(items) - summary["not_verified"] - summary["off"]
    assert summary["not_verified"] == 0


def test_failed_check_breaks_its_promise() -> None:
    text, spec = thermo()
    items = {p.term: p for p in coverage(spec, text, results(spec, overrides={"write_above_max": "fail"}))}
    assert items["state[0].max"].status == "failed"
    assert items["state[0].min"].status == "verified"


def test_skipped_checks_mark_promises_not_reached() -> None:
    text, spec = thermo()
    skipped = {c.name: "skip" for c in plan_checks(build_context(spec)) if c.group == "robustness"}
    items = {p.term: p for p in coverage(spec, text, results(spec, overrides=skipped))}
    assert items["robustness.concurrent_clients"].status == "skipped"


def test_unobservable_promise_is_listed_with_a_reason() -> None:
    text, spec = thermo()
    data = parse_yaml(text)
    # threshold can only change through SET_THRESHOLD; without it the range cannot be tested.
    data["commands"] = [c for c in data["commands"] if c["name"] != "SET_THRESHOLD"]
    spec2 = validate_data(data)
    items = {p.term: p for p in coverage(spec2, text, results(spec2))}
    assert items["state[1].max"].status == "not_verified"
    assert "cannot be tested" in items["state[1].max"].reason


def test_switched_off_promise_is_off() -> None:
    text, spec = thermo()
    data = parse_yaml(text)
    data["robustness"]["concurrent_clients"] = 0
    spec2 = validate_data(data)
    items = {p.term: p for p in coverage(spec2, text, results(spec2))}
    assert items["robustness.concurrent_clients"].status == "off"
