"""Plan the verification checks for a device contract (spec §4).

Every check is derived from the contract alone, never from a driver's source,
so the same test client checks a generated driver and a hand-written one.

To know what each check should observe, we simulate the device's state in
Python, step by step, exactly as the contract says it must change. Each check
then carries its expected result as plain text, ready to be compared on the
target, plus the contract term it verifies (for example ``state[0].max``).

The order is fixed: functional checks, then range checks, then robustness
checks. A crash caused by a robustness check therefore cannot hide an earlier
result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from resmgr_studio.generator.context import CommandCtx, DeviceCtx, FieldCtx, c_string
from resmgr_studio.spec.format import Placeholder, parse_format
from resmgr_studio.spec.validate import type_limits

# Unknown command numbers sit above the 16-command limit, so a contract never uses them.
UNKNOWN_DCMDS = [
    ("__DION(_DCMD_MISC, 0x7f)", "no data"),
    ("__DIOT(_DCMD_MISC, 0x7e, int32_t)", "data sent to the driver"),
    ("__DIOF(_DCMD_MISC, 0x7d, int32_t)", "data expected back"),
]
OVERSIZED_WRITE_BYTES = 300
CONCURRENT_ITERATIONS = 50

GROUPS = ("basics", "read", "write", "devctl", "range", "robustness")


# --------------------------------------------------------------------------
# Simulated device
# --------------------------------------------------------------------------


def value_text(f: FieldCtx, value: Any) -> str:
    """How a value appears in read() output and in check reports."""
    if f.type == "bool":
        return "true" if value else "false"
    return str(value)


class Simulator:
    def __init__(self, d: DeviceCtx) -> None:
        self.d = d
        self.fields = {f.name: f for f in d.fields}
        self.state: dict[str, Any] = {sf.name: sf.initial for sf in d.spec.state}

    def render(self) -> str:
        out = []
        for seg in parse_format(self.d.spec.read.format):
            if isinstance(seg, Placeholder):
                out.append(value_text(self.fields[seg.field], self.state[seg.field]))
            else:
                out.append(seg.text)
        return "".join(out)

    def text(self, field_name: str) -> str:
        return value_text(self.fields[field_name], self.state[field_name])

    def in_read_format(self, field_name: str) -> bool:
        return any(isinstance(s, Placeholder) and s.field == field_name for s in parse_format(self.d.spec.read.format))


# --------------------------------------------------------------------------
# Check plan
# --------------------------------------------------------------------------


@dataclass
class Verify:
    """How to confirm the state after a check: via a get command, via read(), or not at all."""

    kind: str  # "get" | "read" | "none"
    expected: str = ""
    dcmd: str = "0"
    value_kind: str = "K_I32"
    size: str = "0"
    names: str = "NULL"
    count: str = "0"

    @property
    def expected_c(self) -> str:
        return c_string(self.expected)


@dataclass
class Check:
    name: str
    # Functional: path_exists | open | read | read_eof | write | get | set | action
    # Range and robustness: write_reject | set_reject | short_get | short_set | unknown | readonly | concurrent
    op: str
    description: str
    group: str = "basics"
    contract: str = ""
    expected: str = ""
    expect_err: str = "EOK"
    write_text: str = ""
    dcmd: str = ""
    value_kind: str = ""
    size: str = "0"
    names: str = "NULL"
    count: str = "0"
    payload_lines: list[str] = field(default_factory=list)
    verify: Verify | None = None
    # If a rejected request was wrongly accepted, put the state back so later checks are not affected.
    restore_text: str = ""
    restore_lines: list[str] = field(default_factory=list)
    restore_dcmd: str = ""
    clients: int = 0
    iterations: int = 0

    @property
    def expected_c(self) -> str:
        return c_string(self.expected)

    @property
    def write_text_c(self) -> str:
        return c_string(self.write_text)

    @property
    def restore_text_c(self) -> str:
        return c_string(self.restore_text)


def _value_kind(f: FieldCtx) -> str:
    return {"int32": "K_I32", "uint32": "K_U32", "bool": "K_BOOL", "enum": "K_ENUM", "string": "K_TEXT"}[f.type]


def _payload_size(f: FieldCtx) -> str:
    return f"sizeof({f.payload_type})"


def _names(f: FieldCtx) -> str:
    return f.enum_names if f.is_enum else "NULL"


def _count(f: FieldCtx) -> str:
    return f.enum_count if f.is_enum else "0"


def _numeric_samples(f: FieldCtx) -> list[int]:
    """Values to write to a number field: the range's ends and one value in between."""
    if not f.has_range:
        return [0, -5, 1234] if f.type == "int32" else [0, 7, 1234]
    lo, hi = f.min_value, f.max_value
    middle = 0 if lo < 0 < hi else lo + (hi - lo) // 2
    out: list[int] = []
    for v in (lo, middle, hi):  # end on the maximum, so range checks start from a known edge
        if v not in out:
            out.append(v)
    return out


def write_samples(f: FieldCtx) -> list[tuple[str, Any]]:
    """Valid values to write, as (text written, resulting value)."""
    if f.type in ("int32", "uint32"):
        return [(str(v), v) for v in _numeric_samples(f)]
    if f.type == "bool":
        return [("true", True), ("false", False)]
    if f.type == "enum":
        return [(text, text) for _, text in f.enum_constants]
    short = "hi"
    longest = ("abcdefghijklmnopqrstuvwxyz" * 5)[: f.max_length]
    return [(short, short), (longest, longest)]


def invalid_write(f: FieldCtx) -> str:
    """Text that write() must reject with EINVAL."""
    return {
        "int32": "abc",
        "uint32": "-1",
        "bool": "maybe",
        "enum": "not_a_valid_value",
        "string": "x" * (f.max_length + 1),
    }[f.type]


def _number_payload(f: FieldCtx, v: int) -> list[str]:
    return [f"int32_t v = {v};"] if f.type == "int32" else [f"uint32_t v = {v}u;"]


def _value_payload(f: FieldCtx, v: Any) -> list[str]:
    """C lines declaring `v`, the devctl payload carrying value `v`."""
    if f.type in ("int32", "uint32"):
        return _number_payload(f, v)
    if f.type == "bool":
        return [f"uint8_t v = {1 if v else 0};"]
    if f.type == "enum":
        const = dict((t, c) for c, t in f.enum_constants)[v]
        return [f"uint32_t v = {const};"]
    return [
        f"{f.text_type} v;",
        "memset(&v, 0, sizeof v);",
        f'memcpy(v.value, "{c_string(v)}", {len(v)});',
    ]


def _set_sample(f: FieldCtx, current: Any) -> tuple[Any, list[str]]:
    """A valid value for a set command (different from the current one) and its C payload."""
    if f.type in ("int32", "uint32"):
        if f.has_range:
            v = f.max_value if current != f.max_value else f.min_value
        else:
            v = 4242 if current != 4242 else 4243
        return v, _number_payload(f, v)
    if f.type == "bool":
        v = not current
        return v, _value_payload(f, v)
    if f.type == "enum":
        values = [text for _, text in f.enum_constants]
        v = values[(values.index(current) + 1) % len(values)]
        return v, _value_payload(f, v)
    v = "set-by-test"[: f.max_length]
    if v == current:
        v = "SET-BY-TEST"[: f.max_length]
    return v, _value_payload(f, v)


def _invalid_set(f: FieldCtx) -> list[str] | None:
    """A C payload a set command must reject with EINVAL, if the type has one."""
    if f.type == "bool":
        return ["uint8_t v = 2;"]
    if f.type == "enum":
        return [f"uint32_t v = {f.enum_count};"]
    if f.type == "string":
        return [f"{f.text_type} v;", "memset(&v, 'x', sizeof v); /* no terminating NUL */"]
    return None


def _verify_for(d: DeviceCtx, sim: Simulator, f: FieldCtx) -> Verify:
    """Prefer a get command for the field; fall back to read() if the field is shown there."""
    getter = next((c for c in d.commands if c.kind == "get" and c.field.name == f.name), None)
    if getter is not None:
        return Verify("get", sim.text(f.name), getter.macro, _value_kind(f), _payload_size(f), _names(f), _count(f))
    if sim.in_read_format(f.name):
        return Verify("read", sim.render())
    return Verify("none")


def _alive(sim: Simulator) -> Verify:
    """Confirm the driver still answers and nothing changed, by reading the device."""
    return Verify("read", sim.render())


def plan_checks(d: DeviceCtx) -> list[Check]:
    sim = Simulator(d)
    path = d.spec.path
    index = {sf.name: i for i, sf in enumerate(d.spec.state)}
    checks: list[Check] = [
        Check("path_exists", "path_exists", f"{path} exists and is a character device", "basics", "path"),
        Check("open_rdwr", "open", f"{path} opens for reading and writing", "basics", "permissions"),
        Check("read_initial", "read", "the first read shows the initial state", "read", "read.format",
              expected=sim.render()),
        Check("read_eof", "read_eof", "a second read at the end returns 0 bytes", "read", "read.format"),
    ]

    # --- write() -----------------------------------------------------------
    f = d.write_target
    if f is not None:
        for i, (text, value) in enumerate(write_samples(f), start=1):
            sim.state[f.name] = value
            checks.append(Check(
                f"write_valid_{i}", "write", f"writing \"{text}\" sets {f.name}", "write", "write.target",
                expected=sim.render(), write_text=text + "\n",
            ))
        checks.append(Check(
            "write_invalid", "write", f"invalid text for {f.name} is rejected with EINVAL", "write", "write.target",
            expected=sim.render(), write_text=invalid_write(f) + "\n", expect_err="EINVAL",
        ))
    else:
        checks.append(Check(
            "write_readonly", "write", "writing to a read-only device fails with EROFS", "write", "write",
            expected=sim.render(), write_text="1\n", expect_err="EROFS",
        ))

    # --- devctl() ----------------------------------------------------------
    for i, c in enumerate(d.commands):
        checks.extend(_command_checks(d, sim, c, f"commands[{i}]"))

    # --- ranges ------------------------------------------------------------
    for rf in d.ranged_fields:
        checks.extend(_range_checks(d, sim, rf, f"state[{index[rf.name]}]"))

    # --- robustness --------------------------------------------------------
    checks.extend(_robustness_checks(d, sim))
    return checks


def _command_checks(d: DeviceCtx, sim: Simulator, c: CommandCtx, term: str) -> list[Check]:
    f = c.field
    if c.kind == "get":
        return [Check(
            f"devctl_get_{c.name}", "get", f"{c.name} returns the current {f.name}", "devctl", term,
            expected=sim.text(f.name), dcmd=c.macro, value_kind=_value_kind(f),
            size=_payload_size(f), names=_names(f), count=_count(f),
        )]

    if c.kind == "set":
        value, payload = _set_sample(f, sim.state[f.name])
        sim.state[f.name] = value
        out = [Check(
            f"devctl_set_{c.name}", "set", f"{c.name} changes {f.name} to {value_text(f, value)}", "devctl", term,
            dcmd=c.macro, size="sizeof v", payload_lines=payload, verify=_verify_for(d, sim, f),
        )]
        bad = _invalid_set(f)
        if bad is not None:
            out.append(Check(
                f"devctl_set_{c.name}_invalid", "set", f"{c.name} rejects an invalid {f.name} with EINVAL",
                "devctl", term, dcmd=c.macro, size="sizeof v", payload_lines=bad, expect_err="EINVAL",
                verify=_verify_for(d, sim, f),
            ))
        return out

    # action: applies a fixed value, then the change is confirmed.
    sim.state[f.name] = _action_value(f, c)
    return [Check(
        f"devctl_action_{c.name}", "action", f"{c.name} sets {f.name} to {c.action_value_text}", "devctl", term,
        dcmd=c.macro, verify=_verify_for(d, sim, f),
    )]


def _action_value(f: FieldCtx, c: CommandCtx) -> Any:
    text = c.action_value_text
    if f.type == "bool":
        return text == "true"
    if f.type in ("int32", "uint32"):
        return int(text)
    return text


def _range_checks(d: DeviceCtx, sim: Simulator, f: FieldCtx, term: str) -> list[Check]:
    """Values just outside the declared range must be rejected, by write() and by every set command."""
    type_lo, type_hi = type_limits(f.type)
    edges = []
    if f.min_value > type_lo:
        edges.append(("below_min", f.min_value - 1, f"{term}.min", f"below the minimum ({f.min_value})"))
    if f.max_value < type_hi:
        edges.append(("above_max", f.max_value + 1, f"{term}.max", f"above the maximum ({f.max_value})"))

    out: list[Check] = []
    current = sim.state[f.name]
    if d.write_target is not None and d.write_target.name == f.name:
        for suffix, bad, contract, words in edges:
            out.append(Check(
                f"write_{suffix}", "write_reject", f"writing {bad} ({words}) fails with EINVAL; {f.name} is unchanged",
                "range", contract, write_text=f"{bad}\n", expect_err="EINVAL", verify=_verify_for(d, sim, f),
                restore_text=f"{value_text(f, current)}\n",
            ))
    for c in d.commands:
        if c.kind != "set" or c.field.name != f.name:
            continue
        for suffix, bad, contract, words in edges:
            out.append(Check(
                f"devctl_set_{c.name}_{suffix}", "set_reject",
                f"{c.name} with {bad} ({words}) fails with EINVAL; {f.name} is unchanged",
                "range", contract, dcmd=c.macro, size="sizeof v", payload_lines=_number_payload(f, bad),
                expect_err="EINVAL", verify=_verify_for(d, sim, f),
                restore_dcmd=c.macro, restore_lines=_number_payload(f, current),
            ))
    return out


def _robustness_checks(d: DeviceCtx, sim: Simulator) -> list[Check]:
    r = d.spec.robustness
    out: list[Check] = []

    if r.oversized_write and d.write_target is not None:
        f = d.write_target
        out.append(Check(
            "robust_oversized_write", "write_reject",
            f"a {OVERSIZED_WRITE_BYTES}-byte write fails with EINVAL; the state is unchanged",
            "robustness", "robustness.oversized_write",
            write_text="9" * (OVERSIZED_WRITE_BYTES - 1) + "\n", expect_err="EINVAL", verify=_alive(sim),
            restore_text=f"{sim.text(f.name)}\n",
        ))

    if r.short_payloads:
        for c in d.commands:
            f = c.field
            if c.kind == "get":
                out.append(Check(
                    f"robust_short_{c.name}", "short_get",
                    f"{c.name} with a reply buffer one byte too small fails with EINVAL",
                    "robustness", "robustness.short_payloads",
                    dcmd=c.macro, size=f"{_payload_size(f)} - 1", expect_err="EINVAL", verify=_alive(sim),
                ))
            elif c.kind == "set":
                value_now = sim.state[f.name]
                out.append(Check(
                    f"robust_short_{c.name}", "short_set",
                    f"{c.name} with a payload one byte too small fails with EINVAL; {f.name} is unchanged",
                    "robustness", "robustness.short_payloads",
                    dcmd=c.macro, size="sizeof v - 1", payload_lines=_value_payload(f, _set_sample(f, value_now)[0]),
                    expect_err="EINVAL", verify=_verify_for(d, sim, f),
                    restore_dcmd=c.macro, restore_lines=_value_payload(f, value_now),
                ))

    for n, (dcmd, words) in enumerate(UNKNOWN_DCMDS[: r.unknown_commands], start=1):
        out.append(Check(
            f"robust_unknown_{n}", "unknown", f"an unknown command ({words}) fails with ENOTTY",
            "robustness", "robustness.unknown_commands", dcmd=dcmd, expect_err="ENOTTY", verify=_alive(sim),
        ))

    if r.write_access:
        for c in d.commands:
            if c.kind == "get":
                continue
            f = c.field
            payload = _value_payload(f, _set_sample(f, sim.state[f.name])[0]) if c.kind == "set" else []
            out.append(Check(
                f"robust_readonly_{c.name}", "readonly",
                f"{c.name} on a read-only descriptor fails with EBADF; {f.name} is unchanged",
                "robustness", "robustness.write_access",
                dcmd=c.macro, size="sizeof v" if c.kind == "set" else "0", payload_lines=payload,
                expect_err="EBADF", verify=_verify_for(d, sim, f),
            ))

    if r.concurrent_clients > 0:
        getter = next((c for c in d.commands if c.kind == "get"), None)
        g = getter.field if getter else None
        out.append(Check(
            "robust_concurrent", "concurrent",
            f"{r.concurrent_clients} clients × {CONCURRENT_ITERATIONS} operations at once all get correct answers",
            "robustness", "robustness.concurrent_clients",
            expected=sim.render(), clients=r.concurrent_clients, iterations=CONCURRENT_ITERATIONS,
            verify=Verify("get", sim.text(g.name), getter.macro, _value_kind(g), _payload_size(g), _names(g), _count(g))
            if getter and g else Verify("none"),
        ))
    return out
