"""Data models for a device specification (spec §2).

The models describe the *shape* of a spec: which keys exist and what kind of
value each one holds. The detailed rules (naming, ranges, cross-references,
the 256-byte read limit) live in ``validate.py``, where every problem can be
reported with its exact YAML path and a suggested fix.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

StateType = Literal["int32", "uint32", "bool", "enum", "string"]
CommandKind = Literal["get", "set", "action"]

STATE_TYPES: tuple[str, ...] = ("int32", "uint32", "bool", "enum", "string")
COMMAND_KINDS: tuple[str, ...] = ("get", "set", "action")

# Patterns are published in the JSON Schema for editors and the dashboard.
# They are enforced in validate.py, which gives friendlier error messages.
NAME_PATTERN = r"^[a-z][a-z0-9_]{1,23}$"
FIELD_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
ENUM_VALUE_PATTERN = r"^[a-z][a-z0-9_]{0,23}$"
COMMAND_PATTERN = r"^[A-Z][A-Z0-9_]{1,31}$"
PATH_PATTERN = r"^/dev/[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$"
PERMISSIONS_PATTERN = r"^0?[0-7]{3}$"

DEFAULT_STRING_LENGTH = 32
READ_BUFFER_LIMIT = 256


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StateField(_Strict):
    """One piece of simulated device state, such as a temperature reading."""

    name: str = Field(
        description="C identifier for this field, e.g. `temperature`.",
        json_schema_extra={"pattern": FIELD_PATTERN},
    )
    type: str = Field(
        description="Value type.",
        json_schema_extra={"enum": list(STATE_TYPES)},
    )
    initial: Any = Field(description="Value the device starts with.")
    values: list[Any] | None = Field(
        default=None,
        description="Allowed values (enum only): 2–8 lowercase identifiers.",
    )
    max_length: int | None = Field(
        default=None,
        description="Maximum length in characters (string only), 1–128. Default 32.",
    )

    @property
    def effective_max_length(self) -> int:
        return self.max_length if self.max_length is not None else DEFAULT_STRING_LENGTH


class ReadSpec(_Strict):
    """How the device's state appears when the device file is read."""

    format: str = Field(
        description="Text template. `{field}` inserts a state value; `{{` and `}}` insert literal braces.",
    )


class WriteSpec(_Strict):
    """Which state field a plain write() updates."""

    target: str | None = Field(
        default=None,
        description="State field updated by write(). Omit for a read-only device.",
    )


class Command(_Strict):
    """A devctl() command the device supports."""

    name: str = Field(
        description="UPPER_SNAKE command name, e.g. `SET_THRESHOLD`.",
        json_schema_extra={"pattern": COMMAND_PATTERN},
    )
    kind: str = Field(
        description="`get` (device → client), `set` (client → device) or `action` (applies a fixed value).",
        json_schema_extra={"enum": list(COMMAND_KINDS)},
    )
    field: str = Field(description="The state field this command reads or changes.")
    value: Any = Field(
        default=None,
        description="The value an `action` command applies.",
    )


class DeviceSpec(_Strict):
    """A complete device specification."""

    name: str = Field(
        description="Device name: a lowercase C identifier, 2–24 characters.",
        json_schema_extra={"pattern": NAME_PATTERN},
    )
    description: str = Field(description="One sentence describing the device (200 characters at most).")
    path: str = Field(
        description="Where the device appears, e.g. `/dev/thermo`.",
        json_schema_extra={"pattern": PATH_PATTERN},
    )
    permissions: str = Field(
        default="0666",
        description='Octal permissions as a quoted string, e.g. "0666".',
        json_schema_extra={"pattern": PERMISSIONS_PATTERN},
    )
    state: list[StateField] = Field(description="Simulated device state: 1–8 fields.")
    read: ReadSpec
    write: WriteSpec | None = Field(
        default=None,
        description="Omit (or leave `target` empty) for a read-only device.",
    )
    commands: list[Command] = Field(default_factory=list, description="devctl() commands: 0–16.")

    # Convenience helpers used by validation and code generation.

    def field(self, name: str) -> StateField | None:
        return next((f for f in self.state if f.name == name), None)

    @property
    def write_target(self) -> StateField | None:
        if self.write is None or self.write.target is None:
            return None
        return self.field(self.write.target)

    @property
    def is_read_only(self) -> bool:
        return self.write_target is None

    @property
    def mode(self) -> int:
        return int(self.permissions, 8)
