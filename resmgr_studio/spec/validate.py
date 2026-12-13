"""Loading and validation of device specifications (spec §2.4).

Validation happens in two passes:

1. **Shape.** Pydantic checks that the right keys exist and hold the right
   kind of value. Unknown keys are reported with a "did you mean" hint.
2. **Rules.** Every naming rule, range, cross-reference and size limit is
   checked here, so each problem can be reported with its exact YAML path and
   a clear suggestion.

All problems are collected and reported together, so a user can fix a spec in
one go instead of discovering issues one at a time.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from resmgr_studio.spec.format import FormatError, Placeholder, parse_format
from resmgr_studio.spec.models import (
    COMMAND_KINDS,
    COMMAND_PATTERN,
    ENUM_VALUE_PATTERN,
    FIELD_PATTERN,
    NAME_PATTERN,
    PATH_PATTERN,
    PERMISSIONS_PATTERN,
    READ_BUFFER_LIMIT,
    STATE_TYPES,
    Command,
    DeviceSpec,
    ReadSpec,
    Robustness,
    StateField,
    WriteSpec,
)

MAX_STATE_FIELDS = 8
MAX_COMMANDS = 16
MAX_DESCRIPTION = 200
INT32_MIN, INT32_MAX = -(2**31), 2**31 - 1
UINT32_MAX = 2**32 - 1

# State field names become C struct members, so they must not be C keywords.
C_KEYWORDS = frozenset(
    """auto break case char const continue default do double else enum extern
    float for goto if inline int long register restrict return short signed
    sizeof static struct switch typedef union unsigned void volatile while
    bool true false _bool _complex _imaginary""".split()
)


# --------------------------------------------------------------------------
# Issues
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SpecIssue:
    """One problem in a spec: where it is and what to do about it."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}" if self.path else self.message

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "message": self.message}


class SpecError(Exception):
    """Raised when a spec cannot be loaded or is invalid."""

    def __init__(self, issues: list[SpecIssue], source: str | None = None) -> None:
        self.issues = issues
        self.source = source
        count = len(issues)
        super().__init__(f"{count} problem{'s' if count != 1 else ''} in {source or 'spec'}")


# --------------------------------------------------------------------------
# YAML loading
# --------------------------------------------------------------------------


class _SpecLoader(yaml.SafeLoader):
    """A safe YAML loader where only ``true`` and ``false`` are booleans.

    Standard YAML 1.1 turns ``on``, ``off``, ``yes`` and ``no`` into booleans,
    which would silently break enum values such as ``[off, on]``.
    """


_SpecLoader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:bool"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_SpecLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def parse_yaml(text: str) -> Any:
    """Parse YAML text, turning syntax errors into a readable SpecError."""
    try:
        return yaml.load(text, Loader=_SpecLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}, column {mark.column + 1}" if mark else "unknown position"
        problem = getattr(exc, "problem", None) or str(exc)
        raise SpecError([SpecIssue("", f"YAML syntax error at {where}: {problem}")]) from exc


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def load_spec(path: str | Path) -> DeviceSpec:
    """Load and validate a spec file. Raises SpecError on any problem."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise SpecError([SpecIssue("", f"file not found: {p}")], source=str(p)) from exc
    try:
        return load_spec_text(text)
    except SpecError as err:
        err.source = str(p)
        raise


def load_spec_text(text: str) -> DeviceSpec:
    """Validate a spec given as YAML text."""
    return validate_data(parse_yaml(text))


def validate_data(data: Any) -> DeviceSpec:
    """Validate already-parsed spec data and return the model."""
    if not isinstance(data, dict):
        raise SpecError([SpecIssue("", "a spec must be a YAML mapping (key: value pairs) at the top level")])

    try:
        spec = DeviceSpec.model_validate(data)
    except ValidationError as exc:
        issues = _shape_issues(exc)
        # If the only shape problems are unknown keys, drop them and keep
        # going, so the user sees every other problem in the same report.
        extras = [tuple(e["loc"]) for e in exc.errors() if e["type"] == "extra_forbidden"]
        if len(extras) == len(exc.errors()):
            try:
                cleaned = DeviceSpec.model_validate(_without(data, extras))
            except ValidationError:
                pass
            else:
                issues += check_rules(cleaned)
        raise SpecError(issues) from exc

    issues = check_rules(spec)
    if issues:
        raise SpecError(issues)
    return spec


def _without(data: dict[str, Any], locs: list[tuple[Any, ...]]) -> dict[str, Any]:
    """A deep copy of ``data`` with the keys at ``locs`` removed."""
    import copy

    cleaned = copy.deepcopy(data)
    for loc in locs:
        node: Any = cleaned
        for part in loc[:-1]:
            node = node[part]
        node.pop(loc[-1], None)
    return cleaned


# --------------------------------------------------------------------------
# Pass 1: shape (Pydantic errors made readable)
# --------------------------------------------------------------------------

_MODEL_AT: dict[str, type[BaseModel]] = {
    "": DeviceSpec,
    "state": StateField,
    "read": ReadSpec,
    "write": WriteSpec,
    "commands": Command,
    "robustness": Robustness,
}

MAX_UNKNOWN_COMMANDS = 3
MAX_CONCURRENT_CLIENTS = 16


def _format_loc(loc: tuple[Any, ...]) -> str:
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out


def _shape_issues(exc: ValidationError) -> list[SpecIssue]:
    issues: list[SpecIssue] = []
    for err in exc.errors():
        loc = tuple(err["loc"])
        kind = err["type"]
        if kind == "extra_forbidden":
            key = str(loc[-1])
            parent = str(loc[0]) if len(loc) > 1 else ""
            model = _MODEL_AT.get(parent, DeviceSpec)
            hint = _did_you_mean(key, list(model.model_fields))
            allowed = ", ".join(model.model_fields)
            issues.append(SpecIssue(_format_loc(loc), f"unknown key '{key}'.{hint} Allowed keys: {allowed}."))
        elif kind == "missing":
            issues.append(SpecIssue(_format_loc(loc), "this key is required"))
        elif kind in ("list_type",):
            issues.append(SpecIssue(_format_loc(loc), "should be a list (one '- item' per entry)"))
        elif kind in ("model_type", "model_attributes_type", "dict_type"):
            issues.append(SpecIssue(_format_loc(loc), "should be a mapping of key: value pairs"))
        elif kind == "string_type" and loc and loc[-1] == "permissions":
            issues.append(SpecIssue("permissions", 'write permissions as a quoted string, e.g. "0666"'))
        else:
            msg = err["msg"]
            issues.append(SpecIssue(_format_loc(loc), msg[:1].lower() + msg[1:]))
    return issues


# --------------------------------------------------------------------------
# Pass 2: rules
# --------------------------------------------------------------------------


def _did_you_mean(word: str, candidates: list[str]) -> str:
    match = difflib.get_close_matches(word, candidates, n=1, cutoff=0.6)
    return f" Did you mean '{match[0]}'?" if match else ""


def check_value(field: StateField, value: Any) -> str | None:
    """Return a message if ``value`` is not valid for ``field``, else None."""
    t = field.type
    if t in ("int32", "uint32"):
        if isinstance(value, bool) or not isinstance(value, int):
            return f"expected a whole number for {t} field '{field.name}', got {value!r}"
        lo, hi = type_limits(t)
        if not lo <= value <= hi:
            return f"{value} is out of range for {t} ({lo} to {hi})"
        if field.min is not None and isinstance(field.min, int) and value < field.min:
            return f"{value} is below this field's min ({field.min})"
        if field.max is not None and isinstance(field.max, int) and value > field.max:
            return f"{value} is above this field's max ({field.max})"
    elif t == "bool":
        if not isinstance(value, bool):
            return f"expected true or false for bool field '{field.name}', got {value!r}"
    elif t == "enum":
        allowed = field.values or []
        if value not in allowed:
            hint = _did_you_mean(str(value), [str(v) for v in allowed])
            return f"{value!r} is not one of {allowed}.{hint}"
    elif t == "string":
        if not isinstance(value, str):
            return f"expected text for string field '{field.name}', got {value!r}"
        if len(value) > field.effective_max_length:
            return f"text is {len(value)} characters; max_length is {field.effective_max_length}"
        if any(not 32 <= ord(c) < 127 for c in value):
            return "text may only contain printable ASCII characters (no newlines or tabs)"
    return None


def type_limits(t: str) -> tuple[int, int]:
    """The smallest and largest value a numeric type can hold."""
    return (INT32_MIN, INT32_MAX) if t == "int32" else (0, UINT32_MAX)


def value_range(field: StateField) -> tuple[int, int]:
    """The allowed range of a numeric field: its min/max, or the type's limits."""
    lo, hi = type_limits(field.type)
    return (field.min if field.min is not None else lo, field.max if field.max is not None else hi)


def _check_range(p: str, f: StateField, add) -> bool:  # noqa: ANN001
    """Check min/max on one field. Returns False if they are unusable."""
    ok = True
    if f.type not in ("int32", "uint32"):
        for key in ("min", "max"):
            if getattr(f, key) is not None:
                add(f"{p}.{key}", f"'{key}' is only used by int32 and uint32 fields")
                ok = False
        return ok
    lo, hi = type_limits(f.type)
    for key in ("min", "max"):
        v = getattr(f, key)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int):
            add(f"{p}.{key}", f"expected a whole number, got {v!r}")
            ok = False
        elif not lo <= v <= hi:
            add(f"{p}.{key}", f"{v} does not fit in {f.type} ({lo} to {hi})")
            ok = False
    if ok and f.min is not None and f.max is not None and f.min > f.max:
        add(f"{p}.min", f"min ({f.min}) is greater than max ({f.max})")
        ok = False
    return ok


def _check_robustness(r: Robustness, add) -> None:  # noqa: ANN001
    for key in ("oversized_write", "short_payloads", "write_access"):
        if not isinstance(getattr(r, key), bool):
            add(f"robustness.{key}", "use true or false")
    if isinstance(r.unknown_commands, bool) or not 0 <= r.unknown_commands <= MAX_UNKNOWN_COMMANDS:
        add("robustness.unknown_commands", f"use a number from 0 to {MAX_UNKNOWN_COMMANDS} (0 switches it off)")
    if isinstance(r.concurrent_clients, bool) or not 0 <= r.concurrent_clients <= MAX_CONCURRENT_CLIENTS:
        add("robustness.concurrent_clients", f"use a number from 0 to {MAX_CONCURRENT_CLIENTS} (0 switches it off)")


def worst_case_width(field: StateField) -> int:
    """The most characters a field's value can take when rendered as text."""
    return {
        "int32": len(str(INT32_MIN)),
        "uint32": len(str(UINT32_MAX)),
        "bool": len("false"),
        "enum": max((len(str(v)) for v in field.values or []), default=0),
        "string": field.effective_max_length,
    }.get(field.type, 0)


def check_rules(spec: DeviceSpec) -> list[SpecIssue]:
    """Check every rule in spec §2.3 and return all problems found."""
    issues: list[SpecIssue] = []
    add = lambda path, msg: issues.append(SpecIssue(path, msg))  # noqa: E731

    # --- top level ------------------------------------------------------
    if not re.fullmatch(NAME_PATTERN, spec.name):
        add("name", f"'{spec.name}' must be 2–24 characters: lowercase letters, digits and '_', starting with a letter")

    desc = spec.description.strip()
    if not desc:
        add("description", "add a one-sentence description of the device")
    elif len(desc) > MAX_DESCRIPTION:
        add("description", f"is {len(desc)} characters; keep it to {MAX_DESCRIPTION} or fewer")
    elif "\n" in desc:
        add("description", "should be a single line")

    if not re.fullmatch(PATH_PATTERN, spec.path) or "/../" in spec.path + "/" or spec.path.endswith("/."):
        hint = f" Try '/dev/{spec.name}'." if re.fullmatch(NAME_PATTERN, spec.name) else ""
        add("path", f"'{spec.path}' must be an absolute path under /dev/, e.g. /dev/thermo.{hint}")

    if not re.fullmatch(PERMISSIONS_PATTERN, spec.permissions):
        add("permissions", f"'{spec.permissions}' is not valid octal permissions; use a value like \"0666\" or \"0644\"")

    # --- state ----------------------------------------------------------
    if not 1 <= len(spec.state) <= MAX_STATE_FIELDS:
        add("state", f"has {len(spec.state)} fields; a device needs between 1 and {MAX_STATE_FIELDS}")

    seen_fields: set[str] = set()
    for i, f in enumerate(spec.state):
        p = f"state[{i}]"
        if not re.fullmatch(FIELD_PATTERN, f.name):
            add(f"{p}.name", f"'{f.name}' must be a lowercase C identifier (letters, digits, '_'; up to 32 characters)")
        elif f.name in C_KEYWORDS:
            add(f"{p}.name", f"'{f.name}' is a reserved word in C; choose another name, e.g. '{f.name}_value'")
        if f.name in seen_fields:
            add(f"{p}.name", f"'{f.name}' is already used by another state field")
        seen_fields.add(f.name)

        if f.type not in STATE_TYPES:
            add(f"{p}.type", f"'{f.type}' is not a supported type.{_did_you_mean(f.type, list(STATE_TYPES))} "
                f"Supported: {', '.join(STATE_TYPES)}.")
            continue

        if f.type == "enum":
            if f.values is None:
                add(f"{p}.values", "an enum field needs a list of allowed values, e.g. [locked, unlocked]")
                continue
            if not 2 <= len(f.values) <= 8:
                add(f"{p}.values", f"has {len(f.values)} values; an enum needs between 2 and 8")
            seen_values: set[str] = set()
            for j, v in enumerate(f.values):
                if not isinstance(v, str) or not re.fullmatch(ENUM_VALUE_PATTERN, v):
                    add(f"{p}.values[{j}]", f"{v!r} must be a lowercase identifier, e.g. 'locked'")
                elif v in seen_values:
                    add(f"{p}.values[{j}]", f"'{v}' is listed more than once")
                seen_values.add(str(v))
        elif f.values is not None:
            add(f"{p}.values", "'values' is only used by enum fields")

        if f.type == "string":
            if f.max_length is not None and not 1 <= f.max_length <= 128:
                add(f"{p}.max_length", f"{f.max_length} is out of range; use 1 to 128")
                continue
        elif f.max_length is not None:
            add(f"{p}.max_length", "'max_length' is only used by string fields")

        if not _check_range(p, f, add):
            continue

        msg = check_value(f, f.initial)
        if msg:
            add(f"{p}.initial", msg)

    field_names = [f.name for f in spec.state]

    # --- read -----------------------------------------------------------
    try:
        segments = parse_format(spec.read.format)
    except FormatError as exc:
        add("read.format", str(exc))
        segments = []
    else:
        used = [s.field for s in segments if isinstance(s, Placeholder)]
        if not used:
            add("read.format", "must show at least one state field, e.g. \"{" + (field_names[0] if field_names else "value") + "}\\n\"")
        for name in dict.fromkeys(used):
            if name not in field_names:
                add("read.format", f"'{{{name}}}' is not a state field.{_did_you_mean(name, field_names)}")
        literal = "".join(s.text for s in segments if not isinstance(s, Placeholder))
        if any(not (32 <= ord(c) < 127 or c in "\n\t") for c in literal):
            add("read.format", "may only contain printable ASCII text, newlines and tabs")
        width = len(literal) + sum(
            worst_case_width(f) for s in segments if isinstance(s, Placeholder) and (f := spec.field(s.field))
        )
        if width > READ_BUFFER_LIMIT:
            add("read.format", f"can render up to {width} bytes; the limit is {READ_BUFFER_LIMIT}. "
                "Shorten the text or reduce string max_length.")

    # --- write ----------------------------------------------------------
    if spec.write is not None and spec.write.target is not None and spec.write.target not in field_names:
        add("write.target", f"'{spec.write.target}' is not a state field.{_did_you_mean(spec.write.target, field_names)}")

    # --- commands -------------------------------------------------------
    if len(spec.commands) > MAX_COMMANDS:
        add("commands", f"has {len(spec.commands)} commands; the limit is {MAX_COMMANDS}")

    seen_cmds: set[str] = set()
    for i, c in enumerate(spec.commands):
        p = f"commands[{i}]"
        if not re.fullmatch(COMMAND_PATTERN, c.name):
            add(f"{p}.name", f"'{c.name}' must be UPPER_SNAKE_CASE, e.g. SET_THRESHOLD")
        if c.name in seen_cmds:
            add(f"{p}.name", f"'{c.name}' is already used by another command")
        seen_cmds.add(c.name)

        if c.kind not in COMMAND_KINDS:
            add(f"{p}.kind", f"'{c.kind}' is not a command kind.{_did_you_mean(c.kind, list(COMMAND_KINDS))} "
                "Use get, set or action.")

        target = spec.field(c.field)
        if target is None:
            add(f"{p}.field", f"'{c.field}' is not a state field.{_did_you_mean(c.field, field_names)}")

        if c.kind == "action":
            if c.value is None:
                add(f"{p}.value", "an action command needs the value it applies, e.g. value: locked")
            elif target is not None and target.type in STATE_TYPES:
                msg = check_value(target, c.value)
                if msg:
                    add(f"{p}.value", msg)
        elif c.value is not None and c.kind in COMMAND_KINDS:
            add(f"{p}.value", f"'value' is only used by action commands, not '{c.kind}'")

    # --- robustness -----------------------------------------------------
    _check_robustness(spec.robustness, add)

    return issues
