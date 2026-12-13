"""Plan the verification checks for a device (spec §4).

The generated test client is a straight list of checks. To know what each
check should observe, we simulate the device's state in Python, step by step,
exactly as the resource manager will change it. Each check then carries its
expected result as plain text, ready to be compared on the target.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from resmgr_studio.generator.context import CommandCtx, DeviceCtx, FieldCtx, c_string
from resmgr_studio.spec.format import Placeholder, parse_format

UNKNOWN_DCMD_NUMBER = 0x7F  # above the 16-command limit, so never used by a spec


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
    """How to confirm a state change: via a get command, via read(), or not at all."""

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
    op: str  # path_exists | open | read | read_eof | write | get | set | action | unknown
    description: str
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

    @property
    def expected_c(self) -> str:
        return c_string(self.expected)

    @property
    def write_text_c(self) -> str:
        return c_string(self.write_text)


def _value_kind(f: FieldCtx) -> str:
    return {"int32": "K_I32", "uint32": "K_U32", "bool": "K_BOOL", "enum": "K_ENUM", "string": "K_TEXT"}[f.type]


def _payload_size(f: FieldCtx) -> str:
    return f"sizeof({f.payload_type})"


def _names(f: FieldCtx) -> str:
    return f.enum_names if f.is_enum else "NULL"


def _count(f: FieldCtx) -> str:
    return f.enum_count if f.is_enum else "0"


def write_samples(f: FieldCtx) -> list[tuple[str, Any]]:
    """Valid values to write, as (text written, resulting value)."""
    if f.type == "int32":
        return [("0", 0), ("-5", -5), ("1234", 1234)]
    if f.type == "uint32":
        return [("0", 0), ("7", 7), ("1234", 1234)]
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


def _set_sample(f: FieldCtx, current: Any) -> tuple[Any, list[str]]:
    """A valid value for a set command (different from the current one) and its C payload."""
    if f.type == "int32":
        v = 4242 if current != 4242 else 4243
        return v, [f"int32_t v = {v};"]
    if f.type == "uint32":
        v = 4242 if current != 4242 else 4243
        return v, [f"uint32_t v = {v}u;"]
    if f.type == "bool":
        v = not current
        return v, [f"uint8_t v = {1 if v else 0};"]
    if f.type == "enum":
        values = [text for _, text in f.enum_constants]
        v = values[(values.index(current) + 1) % len(values)]
        const = dict((t, c) for c, t in f.enum_constants)[v]
        return v, [f"uint32_t v = {const};"]
    v = "set-by-test"[: f.max_length]
    if v == current:
        v = "SET-BY-TEST"[: f.max_length]
    return v, [
        f"{f.text_type} v;",
        "memset(&v, 0, sizeof v);",
        f'memcpy(v.value, "{c_string(v)}", {len(v)});',
    ]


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


def plan_checks(d: DeviceCtx) -> list[Check]:
    sim = Simulator(d)
    path = d.spec.path
    checks: list[Check] = [
        Check("path_exists", "path_exists", f"{path} exists and is a character device"),
        Check("open_rdwr", "open", f"{path} opens for reading and writing"),
        Check("read_initial", "read", "the first read shows the initial state", expected=sim.render()),
        Check("read_eof", "read_eof", "a second read at the end returns 0 bytes"),
    ]

    # --- write() -----------------------------------------------------------
    f = d.write_target
    if f is not None:
        for i, (text, value) in enumerate(write_samples(f), start=1):
            sim.state[f.name] = value
            checks.append(Check(
                f"write_valid_{i}", "write", f"writing \"{text}\" sets {f.name}",
                expected=sim.render(), write_text=text + "\n",
            ))
        checks.append(Check(
            "write_invalid", "write", f"invalid text for {f.name} is rejected with EINVAL",
            expected=sim.render(), write_text=invalid_write(f) + "\n", expect_err="EINVAL",
        ))
    else:
        checks.append(Check(
            "write_readonly", "write", "writing to a read-only device fails with EROFS",
            expected=sim.render(), write_text="1\n", expect_err="EROFS",
        ))

    # --- devctl() ----------------------------------------------------------
    for c in d.commands:
        checks.extend(_command_checks(d, sim, c))

    unknown = f"__DION(_DCMD_MISC, 0x{UNKNOWN_DCMD_NUMBER:02x})"
    checks.append(Check("devctl_unknown", "unknown", "an unknown command fails with ENOSYS",
                        dcmd=unknown, expect_err="ENOSYS"))
    return checks


def _command_checks(d: DeviceCtx, sim: Simulator, c: CommandCtx) -> list[Check]:
    f = c.field
    if c.kind == "get":
        return [Check(
            f"devctl_get_{c.name}", "get", f"{c.name} returns the current {f.name}",
            expected=sim.text(f.name), dcmd=c.macro, value_kind=_value_kind(f),
            size=_payload_size(f), names=_names(f), count=_count(f),
        )]

    if c.kind == "set":
        value, payload = _set_sample(f, sim.state[f.name])
        sim.state[f.name] = value
        out = [Check(
            f"devctl_set_{c.name}", "set", f"{c.name} changes {f.name} to {value_text(f, value)}",
            dcmd=c.macro, size="sizeof v", payload_lines=payload, verify=_verify_for(d, sim, f),
        )]
        bad = _invalid_set(f)
        if bad is not None:
            out.append(Check(
                f"devctl_set_{c.name}_invalid", "set", f"{c.name} rejects an invalid {f.name} with EINVAL",
                dcmd=c.macro, size="sizeof v", payload_lines=bad, expect_err="EINVAL",
                verify=_verify_for(d, sim, f),
            ))
        return out

    # action: applies a fixed value, then the change is confirmed.
    sim.state[f.name] = _action_value(f, c)
    return [Check(
        f"devctl_action_{c.name}", "action", f"{c.name} sets {f.name} to {c.action_value_text}",
        dcmd=c.macro, verify=_verify_for(d, sim, f),
    )]


def _action_value(f: FieldCtx, c: CommandCtx) -> Any:
    text = c.action_value_text
    if f.type == "bool":
        return text == "true"
    if f.type in ("int32", "uint32"):
        return int(text)
    return text
