"""Render a device spec into a complete QNX project (spec §3).

The output is deterministic: the same spec always produces byte-identical
files, so generated code can be reviewed and diffed with confidence.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from jinja2 import Environment, PackageLoader, StrictUndefined

from resmgr_studio.generator.checks import plan_checks
from resmgr_studio.generator.context import DeviceCtx, build_context
from resmgr_studio.spec.models import DeviceSpec

_env = Environment(
    loader=PackageLoader("resmgr_studio.generator", "templates"),
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
    undefined=StrictUndefined,
    autoescape=False,
)


def _sample_write(d: DeviceCtx) -> str:
    """A valid value to show in the README's write example."""
    f = d.write_target
    if f is None:
        return ""
    return {
        "int32": "25",
        "uint32": "80",
        "bool": "true",
        "enum": f.enum_constants[-1][1] if f.enum_constants else "",
        "string": "hello",
    }[f.type]


def generate(spec: DeviceSpec, spec_text: str | None = None) -> dict[str, str]:
    """Return the generated project as ``{relative path: file content}``."""
    d = build_context(spec)
    n = spec.name
    files = {
        f"src/{n}_resmgr.c": _env.get_template("resmgr.c.j2").render(d=d),
        f"src/{n}_devctl.h": _env.get_template("devctl.h.j2").render(d=d),
        f"test/{n}_test.c": _env.get_template("test.c.j2").render(d=d, checks=plan_checks(d)),
        "Makefile": _env.get_template("Makefile.j2").render(d=d),
        "README.md": _env.get_template("README.md.j2").render(d=d, sample_write=_sample_write(d)),
        "spec.yaml": spec_text if spec_text is not None else _dump_spec(spec),
    }
    return dict(sorted(files.items()))


def _dump_spec(spec: DeviceSpec) -> str:
    data = spec.model_dump(mode="json", exclude_none=True)
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def write_project(files: dict[str, str], out_dir: Path) -> list[Path]:
    """Write generated files under ``out_dir`` with Unix line endings.

    A file whose content is already identical is left untouched, so its
    timestamp stays put and `make` only rebuilds what actually changed.
    """
    written = []
    for rel, content in files.items():
        path = out_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        unchanged = False
        if path.is_file():
            with path.open("r", encoding="utf-8", newline="") as fh:
                unchanged = fh.read() == content
        if not unchanged:
            with path.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(content)
        written.append(path)
    return written
