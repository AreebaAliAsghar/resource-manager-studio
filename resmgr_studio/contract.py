"""Tie check results back to the contract (spec §4.3).

Every check names the contract term it verifies, such as ``state[0].max`` or
``robustness.short_payloads``. This module finds where each term is written in
the YAML file, and builds a coverage map: every promise in the contract, the
checks that verified it, and whether it held. A promise that no check could
observe is listed as *not verified*, with the reason, rather than left out.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import yaml

from resmgr_studio.spec.models import DeviceSpec
from resmgr_studio.spec.validate import type_limits, value_range
from resmgr_studio.verify import CheckResult

# --------------------------------------------------------------------------
# Where each term is in the YAML file
# --------------------------------------------------------------------------


def term_lines(text: str) -> dict[str, int]:
    """Map every key path in the YAML text ("state[0].max", "commands[1]", ...) to its 1-based line."""
    try:
        root = yaml.compose(text)
    except yaml.YAMLError:
        return {}
    lines: dict[str, int] = {}

    def walk(node: yaml.Node, path: str) -> None:
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                child = f"{path}.{key.value}" if path else str(key.value)
                lines[child] = key.start_mark.line + 1
                walk(value, child)
        elif isinstance(node, yaml.SequenceNode):
            for i, item in enumerate(node.value):
                child = f"{path}[{i}]"
                lines[child] = item.start_mark.line + 1
                walk(item, child)

    if root is not None:
        walk(root, "")
    return lines


def line_for(term: str, lines: dict[str, int]) -> int | None:
    """The line of a term, or of its nearest written parent (defaults are not in the file)."""
    t = term
    while t:
        if t in lines:
            return lines[t]
        cut = max(t.rfind("."), t.rfind("["))
        t = t[:cut] if cut > 0 else ""
    return None


def with_lines(checks: list[CheckResult], text: str) -> list[CheckResult]:
    """Copies of the checks with contract_line filled in."""
    from dataclasses import replace

    lines = term_lines(text)
    return [replace(c, contract_line=line_for(c.contract, lines)) if c.contract else c for c in checks]


# --------------------------------------------------------------------------
# Coverage map
# --------------------------------------------------------------------------


@dataclass
class Promise:
    term: str
    description: str
    status: str = "not_verified"  # verified | failed | skipped | not_verified | off
    line: int | None = None
    checks: list[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def promises(spec: DeviceSpec) -> list[Promise]:
    """Every promise the contract makes, with the reason when one cannot be observed."""
    out = [
        Promise("path", f"the device appears at {spec.path} as a character device"),
        Promise("permissions", f"it opens for reading and writing (permissions {spec.permissions})"),
        Promise("read.format", "read() shows the state in the declared format, then reports end of file"),
    ]
    target = spec.write_target
    if target is not None:
        out.append(Promise("write.target", f"write() sets {target.name}, and rejects invalid text with EINVAL"))
    else:
        out.append(Promise("write", "the device is read-only: write() fails with EROFS"))

    for i, c in enumerate(spec.commands):
        out.append(Promise(f"commands[{i}]", f"{c.name} ({c.kind} {c.field})"))

    for i, f in enumerate(spec.state):
        if f.type not in ("int32", "uint32") or not f.has_range:
            continue
        lo, hi = value_range(f)
        type_lo, type_hi = type_limits(f.type)
        changeable = (target is not None and target.name == f.name) or any(
            c.kind == "set" and c.field == f.name for c in spec.commands
        )
        for key, bound, type_bound, words in (("min", lo, type_lo, "≥"), ("max", hi, type_hi, "≤")):
            if getattr(f, key) is None:
                continue
            p = Promise(f"state[{i}].{key}", f"{f.name} {words} {bound}: values outside are rejected with EINVAL")
            if bound == type_bound:
                p.reason = f"{bound} is already the limit of {f.type}, so no value can be outside it"
            elif not changeable:
                p.reason = "no write() or set command can change this field, so the range cannot be tested"
            out.append(p)

    r = spec.robustness
    has_get_set = any(c.kind in ("get", "set") for c in spec.commands)
    has_changes = any(c.kind in ("set", "action") for c in spec.commands)
    robust = [
        ("oversized_write", r.oversized_write, "a write() over 256 bytes fails with EINVAL",
         "" if target is not None else "the device is read-only, so every write() is refused anyway"),
        ("short_payloads", r.short_payloads, "a get or set with a payload one byte too small fails with EINVAL",
         "" if has_get_set else "the contract has no get or set commands"),
        ("unknown_commands", r.unknown_commands > 0, f"{r.unknown_commands} unknown command codes fail with ENOTTY", ""),
        ("write_access", r.write_access, "set and action commands need a descriptor opened for writing (EBADF)",
         "" if has_changes else "the contract has no set or action commands"),
        ("concurrent_clients", r.concurrent_clients > 0,
         f"{r.concurrent_clients} clients at once all get correct answers", ""),
    ]
    for key, enabled, text, reason in robust:
        p = Promise(f"robustness.{key}", text, reason=reason)
        if not enabled:
            p.status, p.reason = "off", "switched off in the contract"
        out.append(p)
    return out


def coverage(spec: DeviceSpec, text: str, checks: list[CheckResult]) -> list[Promise]:
    """The coverage map: each promise with the checks that verified it and the outcome."""
    lines = term_lines(text)
    by_term: dict[str, list[CheckResult]] = {}
    for c in checks:
        by_term.setdefault(c.contract, []).append(c)

    result = promises(spec)
    for p in result:
        p.line = line_for(p.term, lines)
        if p.status == "off":
            continue
        mine = by_term.get(p.term, [])
        p.checks = [c.check for c in mine]
        if not mine:
            p.status = "not_verified"
            p.reason = p.reason or "no check covers this promise"
        elif any(c.status == "fail" for c in mine):
            p.status = "failed"
        elif all(c.status == "skip" for c in mine):
            p.status = "skipped"
            p.reason = "the driver stopped before this was checked"
        else:
            p.status = "verified"
            p.reason = ""
    return result


def coverage_summary(items: list[Promise]) -> dict[str, int]:
    counts = {"verified": 0, "failed": 0, "skipped": 0, "not_verified": 0, "off": 0}
    for p in items:
        counts[p.status] = counts.get(p.status, 0) + 1
    return counts
