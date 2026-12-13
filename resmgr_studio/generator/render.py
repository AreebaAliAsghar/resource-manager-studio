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


def contract_files(spec: DeviceSpec) -> dict[str, str]:
    """What a developer needs to implement the contract by hand (spec §6.1)."""
    d = build_context(spec)
    return {
        f"{spec.name}_devctl.h": _env.get_template("devctl.h.j2").render(d=d),
        "CONTRACT.md": render_contract_md(spec),
    }


def check_project(spec: DeviceSpec, spec_text: str | None = None) -> dict[str, str]:
    """The project for checking a hand-written driver: everything except the generated driver."""
    files = generate(spec, spec_text)
    n = spec.name
    del files[f"src/{n}_resmgr.c"], files["README.md"]
    files["CONTRACT.md"] = render_contract_md(spec)
    return dict(sorted(files.items()))


def render_contract_md(spec: DeviceSpec) -> str:
    from resmgr_studio.contract import promises
    from resmgr_studio.spec.validate import value_range

    d = build_context(spec)
    checks = plan_checks(d)

    allowed: dict[str, str] = {}
    for f in spec.state:
        if f.type in ("int32", "uint32"):
            lo, hi = value_range(f)
            allowed[f.name] = f"{lo} to {hi}" + (" (declared range)" if f.has_range else "")
        elif f.type == "bool":
            allowed[f.name] = "`true`, `false`"
        elif f.type == "enum":
            allowed[f.name] = ", ".join(f"`{v}`" for v in f.values or [])
        else:
            allowed[f.name] = f"printable text, up to {f.effective_max_length} characters"

    behaviour: dict[str, str] = {}
    for c in d.commands:
        f = c.field
        if c.kind == "get":
            behaviour[c.name] = f"Returns `{f.name}`"
        elif c.kind == "set":
            behaviour[c.name] = (f"Sets `{f.name}`. Outside the allowed values: `EINVAL`, and nothing changes. "
                                 "Needs a descriptor opened for writing (else `EBADF`).")
        else:
            behaviour[c.name] = (f"Sets `{f.name}` to `{c.action_value_text}`. "
                                 "Needs a descriptor opened for writing (else `EBADF`).")

    names = {"basics": "Basics", "read": "read()", "write": "write()", "devctl": "devctl()",
             "range": "Ranges", "robustness": "Robustness"}
    groups: list[tuple[str, list]] = []
    for c in checks:
        title = names.get(c.group, c.group)
        if not groups or groups[-1][0] != title:
            groups.append((title, []))
        groups[-1][1].append(c)

    robust = [p for p in promises(spec) if p.term.startswith("robustness.")]
    return _env.get_template("CONTRACT.md.j2").render(
        d=d, checks=checks, allowed=allowed, behaviour=behaviour, groups=groups, robust=robust,
        sample_write=_sample_write(d),
    )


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
