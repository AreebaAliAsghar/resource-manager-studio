"""Parsing of ``read.format`` templates.

A template is plain text with ``{field}`` placeholders. ``{{`` and ``}}``
produce literal braces. Anything else inside braces is an error, which keeps
templates simple to read and straightforward to turn into C code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_PLACEHOLDER = re.compile(r"[a-z][a-z0-9_]*")


@dataclass(frozen=True)
class Literal:
    text: str


@dataclass(frozen=True)
class Placeholder:
    field: str


Segment = Literal | Placeholder


class FormatError(ValueError):
    """Raised when a template cannot be parsed."""


def parse_format(template: str) -> list[Segment]:
    """Split a template into literal text and placeholders.

    Adjacent literal text is merged, so the result is as short as possible.
    """
    segments: list[Segment] = []
    buffer: list[str] = []
    i = 0
    n = len(template)

    def flush() -> None:
        if buffer:
            segments.append(Literal("".join(buffer)))
            buffer.clear()

    while i < n:
        ch = template[i]
        if ch == "{":
            if i + 1 < n and template[i + 1] == "{":
                buffer.append("{")
                i += 2
                continue
            end = template.find("}", i + 1)
            if end == -1:
                raise FormatError(f"unclosed '{{' at position {i}. Use '{{{{' for a literal brace.")
            name = template[i + 1 : end]
            if not _PLACEHOLDER.fullmatch(name):
                raise FormatError(
                    f"'{{{name}}}' is not a valid placeholder. Use '{{field_name}}', "
                    "or '{{' and '}}' for literal braces."
                )
            flush()
            segments.append(Placeholder(name))
            i = end + 1
        elif ch == "}":
            if i + 1 < n and template[i + 1] == "}":
                buffer.append("}")
                i += 2
                continue
            raise FormatError(f"unmatched '}}' at position {i}. Use '}}}}' for a literal brace.")
        else:
            buffer.append(ch)
            i += 1
    flush()
    return segments


def placeholders(template: str) -> list[str]:
    """Field names used in a template, in order of first appearance."""
    seen: list[str] = []
    for seg in parse_format(template):
        if isinstance(seg, Placeholder) and seg.field not in seen:
            seen.append(seg.field)
    return seen
