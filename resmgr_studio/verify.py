"""Parse the output of a generated verification client (spec §4).

The client prints one JSON object per check, then a summary line. This module
turns that stream into a structured report. It is deliberately forgiving:
stray lines (for example a crash message) are kept rather than discarded, and
a missing summary marks the run as incomplete, so a crashed client can never
look like a pass.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field

STATUSES = ("pass", "fail", "skip")


@dataclass(frozen=True)
class CheckResult:
    check: str
    status: str
    expected: str = ""
    actual: str = ""
    detail: str = ""
    ms: float = 0.0
    group: str = ""
    contract: str = ""  # the contract term this check verifies, e.g. "state[0].max"
    contract_line: int | None = None  # where that term is in the YAML file (filled in on the host)

    @property
    def passed(self) -> bool:
        return self.status == "pass"


@dataclass
class TestReport:
    checks: list[CheckResult] = field(default_factory=list)
    summary: dict[str, int] | None = None
    stray_lines: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        """True if the client reached the end and printed its summary."""
        return self.summary is not None

    @property
    def passed_count(self) -> int:
        return sum(1 for c in self.checks if c.status == "pass")

    @property
    def failed_count(self) -> int:
        return sum(1 for c in self.checks if c.status == "fail")

    @property
    def skipped_count(self) -> int:
        return sum(1 for c in self.checks if c.status == "skip")

    @property
    def consistent(self) -> bool:
        """True if the summary agrees with the individual check lines."""
        if self.summary is None:
            return False
        return (
            self.summary.get("passed") == self.passed_count
            and self.summary.get("failed") == self.failed_count
            and self.summary.get("skipped", 0) == self.skipped_count
        )

    @property
    def ok(self) -> bool:
        """The run counts as a pass only if it finished, every check passed, and the counts agree."""
        return self.complete and self.consistent and bool(self.checks) and self.failed_count == 0 and self.skipped_count == 0

    @property
    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if c.status != "pass"]

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "complete": self.complete,
            "passed": self.passed_count,
            "failed": self.failed_count,
            "skipped": self.skipped_count,
            "checks": [asdict(c) for c in self.checks],
            "stray_lines": self.stray_lines,
        }


def parse_line(line: str) -> CheckResult | dict[str, int] | None:
    """Parse one line: a CheckResult, a summary dict, or None if it is not ours."""
    text = line.strip()
    if not text.startswith("{"):
        return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    if "summary" in obj and isinstance(obj["summary"], dict):
        return {k: int(v) for k, v in obj["summary"].items()}
    if "check" in obj and obj.get("status") in STATUSES:
        return CheckResult(
            check=str(obj["check"]),
            status=str(obj["status"]),
            expected=str(obj.get("expected", "")),
            actual=str(obj.get("actual", "")),
            detail=str(obj.get("detail", "")),
            ms=float(obj.get("ms", 0.0)),
            group=str(obj.get("group", "")),
            contract=str(obj.get("contract", "")),
        )
    return None


def parse_output(lines: Iterable[str]) -> TestReport:
    report = TestReport()
    for line in lines:
        parsed = parse_line(line)
        if isinstance(parsed, CheckResult):
            report.checks.append(parsed)
        elif isinstance(parsed, dict):
            report.summary = parsed
        elif line.strip():
            report.stray_lines.append(line.rstrip("\n"))
    return report
