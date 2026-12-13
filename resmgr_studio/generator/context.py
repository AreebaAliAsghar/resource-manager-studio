"""Turn a validated DeviceSpec into the names and C snippets the templates use.

Keeping this logic in Python (rather than in Jinja) means the templates stay
readable, and every naming or escaping rule can be unit-tested on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from resmgr_studio.spec.format import Placeholder, parse_format
from resmgr_studio.spec.models import READ_BUFFER_LIMIT, Command, DeviceSpec, StateField
from resmgr_studio.spec.validate import INT32_MIN, type_limits, value_range

WRITE_LIMIT = 256
DCMD_BASE = 0x01


def c_string(text: str) -> str:
    """Escape text as the inside of a C string literal (no surrounding quotes)."""
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "?":
            out.append("\\?")  # avoid accidental trigraphs
        else:
            out.append(ch)
    return "".join(out)


@dataclass
class FieldCtx:
    """A state field, with everything the templates need to know about it."""

    name: str
    type: str
    c_type: str  # type of the member in the state struct
    payload_type: str  # type carried by devctl messages
    initial_c: str  # C initialiser expression
    max_length: int = 0
    enum_type: str = ""
    enum_names: str = ""  # name of the const char* table
    enum_count: str = ""  # macro holding the number of enum values
    enum_constants: list[tuple[str, str]] = field(default_factory=list)  # (CONSTANT, "text")
    text_type: str = ""  # struct wrapper for string payloads
    # Declared range (int32/uint32 only). The macros are always defined for a
    # ranged field; the C comparisons are only emitted for a bound that is
    # tighter than the type itself, so no "comparison is always false" warnings.
    has_range: bool = False
    min_value: int = 0
    max_value: int = 0
    min_macro: str = ""
    max_macro: str = ""
    min_c: str = ""
    max_c: str = ""
    check_min: bool = False
    check_max: bool = False

    @property
    def is_enum(self) -> bool:
        return self.type == "enum"

    def out_of_range(self, var: str) -> str:
        """C condition that is true when `var` is outside the declared range ("" if nothing to check)."""
        parts = []
        if self.check_min:
            parts.append(f"{var} < {self.min_macro}")
        if self.check_max:
            parts.append(f"{var} > {self.max_macro}")
        return " || ".join(parts)

    @property
    def log_format(self) -> str:
        """printf format expression (inside a C string) that shows this field's value."""
        return {
            "int32": '%" PRId32 "',
            "uint32": '%" PRIu32 "',
            "bool": "%s",
            "enum": "%s",
            "string": '\\"%s\\"',
        }[self.type]

    @property
    def log_arg(self) -> str:
        member = f"state.{self.name}"
        if self.type == "bool":
            return f'{member} ? "true" : "false"'
        if self.type == "enum":
            return f"{self.enum_names}[{member}]"
        return member

    @property
    def is_string(self) -> bool:
        return self.type == "string"


@dataclass
class CommandCtx:
    name: str
    kind: str
    field: FieldCtx
    macro: str  # e.g. THERMO_DCMD_SET_THRESHOLD
    number: int
    action_value_c: str = ""
    action_value_text: str = ""


@dataclass
class DeviceCtx:
    spec: DeviceSpec
    name: str
    upper: str
    fields: list[FieldCtx]
    commands: list[CommandCtx]
    read_format_c: str  # complete printf format as a C expression
    read_args: list[str]
    write_target: FieldCtx | None
    read_buffer_size: int = READ_BUFFER_LIMIT + 1
    write_limit: int = WRITE_LIMIT
    msg_max_size: int = 2048

    @property
    def has_set_or_action(self) -> bool:
        return any(c.kind in ("set", "action") for c in self.commands)

    @property
    def has_set(self) -> bool:
        return any(c.kind == "set" for c in self.commands)

    @property
    def uses_inttypes(self) -> bool:
        return any(f.type in ("int32", "uint32") for f in self.fields)

    @property
    def enum_fields(self) -> list[FieldCtx]:
        return [f for f in self.fields if f.is_enum]

    @property
    def string_fields(self) -> list[FieldCtx]:
        return [f for f in self.fields if f.is_string]

    @property
    def ranged_fields(self) -> list[FieldCtx]:
        return [f for f in self.fields if f.has_range]


# --------------------------------------------------------------------------


def _macro_value(text: str) -> str:
    """Parenthesise a negative literal so the macro is safe in any expression."""
    return f"({text})" if text.startswith("-") else text


def _value_c(f: FieldCtx, value: Any) -> str:
    """C expression for a Python value of the given field."""
    if f.type == "int32":
        return "(-2147483647 - 1)" if value == INT32_MIN else str(int(value))
    if f.type == "uint32":
        return f"{int(value)}u"
    if f.type == "bool":
        return "true" if value else "false"
    if f.type == "enum":
        return dict((text, const) for const, text in f.enum_constants)[value]
    if f.type == "string":
        return f'"{c_string(str(value))}"'
    raise ValueError(f"unsupported type {f.type}")


def _field_ctx(device: str, sf: StateField) -> FieldCtx:
    base = f"{device}_{sf.name}"
    if sf.type == "int32":
        fc = FieldCtx(sf.name, sf.type, "int32_t", "int32_t", "")
    elif sf.type == "uint32":
        fc = FieldCtx(sf.name, sf.type, "uint32_t", "uint32_t", "")
    elif sf.type == "bool":
        fc = FieldCtx(sf.name, sf.type, "bool", "uint8_t", "")
    elif sf.type == "enum":
        constants = [(f"{base}_{v}".upper(), v) for v in sf.values or []]
        fc = FieldCtx(
            sf.name,
            sf.type,
            f"{base}_t",
            "uint32_t",
            "",
            enum_type=f"{base}_t",
            enum_names=f"{base}_names",
            enum_count=f"{base}_count".upper(),
            enum_constants=constants,
        )
    elif sf.type == "string":
        fc = FieldCtx(
            sf.name,
            sf.type,
            "char",
            f"{base}_text_t",
            "",
            max_length=sf.effective_max_length,
            text_type=f"{base}_text_t",
        )
    else:  # pragma: no cover - validation guarantees a known type
        raise ValueError(sf.type)
    fc.initial_c = _value_c(fc, sf.initial)
    if sf.type in ("int32", "uint32") and sf.has_range:
        type_lo, type_hi = type_limits(sf.type)
        lo, hi = value_range(sf)
        fc.has_range = True
        fc.min_value, fc.max_value = lo, hi
        fc.min_macro = f"{base}_MIN".upper()
        fc.max_macro = f"{base}_MAX".upper()
        fc.min_c, fc.max_c = (_macro_value(_value_c(fc, v)) for v in (lo, hi))
        fc.check_min, fc.check_max = lo > type_lo, hi < type_hi
    return fc


def _read_format(spec: DeviceSpec, fields: dict[str, FieldCtx]) -> tuple[str, list[str]]:
    """Build the snprintf() format expression and its argument list."""
    parts: list[str] = []  # alternating C string literals and PRI macros
    buf = ""
    args: list[str] = []
    for seg in parse_format(spec.read.format):
        if not isinstance(seg, Placeholder):
            buf += c_string(seg.text).replace("%", "%%")
            continue
        f = fields[seg.field]
        member = f"state.{f.name}"
        if f.type in ("int32", "uint32"):
            buf += "%"
            parts.append(f'"{buf}"')
            parts.append("PRId32" if f.type == "int32" else "PRIu32")
            buf = ""
            args.append(member)
        elif f.type == "bool":
            buf += "%s"
            args.append(f'{member} ? "true" : "false"')
        elif f.type == "enum":
            buf += "%s"
            args.append(f"{f.enum_names}[{member}]")
        else:  # string
            buf += "%s"
            args.append(member)
    if buf or not parts:
        parts.append(f'"{buf}"')
    return " ".join(parts), args


def _command_ctx(device_upper: str, index: int, cmd: Command, fields: dict[str, FieldCtx]) -> CommandCtx:
    f = fields[cmd.field]
    cc = CommandCtx(
        name=cmd.name,
        kind=cmd.kind,
        field=f,
        macro=f"{device_upper}_DCMD_{cmd.name}",
        number=DCMD_BASE + index,
    )
    if cmd.kind == "action":
        cc.action_value_c = _value_c(f, cmd.value)
        cc.action_value_text = str(cmd.value).lower() if f.type == "bool" else str(cmd.value)
    return cc


def build_context(spec: DeviceSpec) -> DeviceCtx:
    fields = [_field_ctx(spec.name, sf) for sf in spec.state]
    by_name = {f.name: f for f in fields}
    fmt, args = _read_format(spec, by_name)
    upper = spec.name.upper()
    return DeviceCtx(
        spec=spec,
        name=spec.name,
        upper=upper,
        fields=fields,
        commands=[_command_ctx(upper, i, c, by_name) for i, c in enumerate(spec.commands)],
        read_format_c=fmt,
        read_args=args,
        write_target=by_name.get(spec.write.target) if spec.write and spec.write.target else None,
    )
