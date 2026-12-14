"""Checking a hand-written driver (spec §6).

Three jobs:

- build the developer's driver with the QNX toolchain, from `.c` files or from
  a directory with a Makefile, against the generated contract header;
- record exactly what was checked (source hashes, contract hash, test-client
  hash), so a verdict can be traced and reproduced;
- write the conformance certificate and JUnit XML.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from resmgr_studio import __version__

QCC_BASE = ["qcc", "-Vgcc_ntox86_64", "-std=gnu11", "-Wall", "-Wextra", "-O2"]
BUILD_TIMEOUT_S = 300
MAX_DIR_FILES = 200
SKIP_DIRS = {".git", "build", "bin", "__pycache__", "node_modules"}


# The hand-written reference driver and its planted bugs (spec §9). The dashboard's fault lab
# can switch on only these flags, so a browser can never pass arbitrary options to the compiler.
REFERENCE_ROOT = Path(__file__).resolve().parent.parent / "examples" / "handwritten"
REFERENCE_DRIVERS: dict[str, dict[str, Any]] = {
    "thermo": {
        "file": "thermo_driver.c",
        "bugs": [
            {"flag": "BUG_RANGE", "title": "Off-by-one range",
             "description": "write() accepts 126, one above the promised maximum of 125.",
             "caught_by": ["write_above_max"]},
            {"flag": "BUG_ERRNO", "title": "Wrong error code",
             "description": "SET_THRESHOLD rejects out-of-range values with ERANGE instead of the promised EINVAL.",
             "caught_by": ["devctl_set_SET_THRESHOLD_below_min", "devctl_set_SET_THRESHOLD_above_max"]},
            {"flag": "BUG_SHORT_CRASH", "title": "Crash on a short payload",
             "description": "SET_THRESHOLD skips the payload-size check and dereferences NULL.",
             "caught_by": ["robust_short_SET_THRESHOLD"]},
            {"flag": "BUG_HANG", "title": "Never replies",
             "description": "GET_THRESHOLD blocks forever. The watchdog stops the run after the test time limit.",
             "caught_by": ["watchdog"]},
        ],
    },
}
KNOWN_BUG_FLAGS = frozenset(b["flag"] for d in REFERENCE_DRIVERS.values() for b in d["bugs"])


def reference_driver(name: str) -> dict[str, Any] | None:
    """The reference driver for a contract: its source and the bugs that can be switched on."""
    entry = REFERENCE_DRIVERS.get(name)
    if entry is None:
        return None
    path = REFERENCE_ROOT / name / entry["file"]
    try:
        source = path.read_text(encoding="utf-8")
    except OSError:
        return None
    return {"contract": name, "files": {entry["file"]: source}, "bugs": entry["bugs"]}


class DriverSourceError(Exception):
    """The --driver arguments cannot be used as given."""


@dataclass
class DriverSource:
    """What `--driver`, `--cflags` and `--args` describe."""

    paths: list[Path]
    cflags: str = ""
    args: str = ""

    def __post_init__(self) -> None:
        if not self.paths:
            raise DriverSourceError("Give the driver with --driver: one or more .c files, or a directory with a Makefile.")
        dirs = [p for p in self.paths if p.is_dir()]
        if dirs and len(self.paths) > 1:
            raise DriverSourceError("Give either one directory with a Makefile, or .c files, not both.")
        for p in self.paths:
            if not p.exists():
                raise DriverSourceError(f"{p} does not exist.")
            if p.is_file() and p.suffix != ".c":
                raise DriverSourceError(f"{p} is not a .c file. To build with your own rules, pass a directory "
                                        "with a Makefile.")
        if dirs and not (dirs[0] / "Makefile").is_file():
            raise DriverSourceError(f"{dirs[0]} has no Makefile. Pass the .c files instead, or add a Makefile "
                                    "that builds $(OUT).")
        try:
            self.cflag_list = shlex.split(self.cflags)
            self.arg_list = shlex.split(self.args)
        except ValueError as err:
            raise DriverSourceError(f"Could not read --cflags or --args: {err}") from err

    @property
    def is_makefile(self) -> bool:
        return self.paths[0].is_dir()

    def source_files(self) -> list[Path]:
        """Every file that went into the driver, for hashing."""
        if not self.is_makefile:
            return [p.resolve() for p in self.paths]
        root = self.paths[0]
        found: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                found.append((Path(dirpath) / name).resolve())
                if len(found) >= MAX_DIR_FILES:
                    return found
        return found


@dataclass
class BuildOutcome:
    ok: bool
    command: list[str]
    lines: list[str] = field(default_factory=list)

    @property
    def first_error(self) -> str:
        return next((line.strip() for line in self.lines if "error" in line.lower()), "")


def build_driver(source: DriverSource, contract_dir: Path, out: Path) -> BuildOutcome:
    """Compile the driver to `out` with qcc, or with the driver's own Makefile."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()  # never test a stale binary
    if source.is_makefile:
        cmd = ["make", "-C", str(source.paths[0]), f"CONTRACT_DIR={contract_dir.resolve()}",
               f"OUT={out.resolve()}", f"EXTRA_CFLAGS={source.cflags}"]
    else:
        cmd = [*QCC_BASE, f"-I{contract_dir.resolve()}", *source.cflag_list, "-o", str(out.resolve()),
               *(str(p.resolve()) for p in source.paths)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=BUILD_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return BuildOutcome(False, cmd, [f"The build took longer than {BUILD_TIMEOUT_S} s."])
    lines = [" ".join(shlex.quote(c) for c in cmd), *(proc.stdout + proc.stderr).splitlines()]
    ok = proc.returncode == 0 and out.is_file()
    if proc.returncode == 0 and not out.is_file():
        lines.append(f"The build finished but did not create {out}. A Makefile must build $(OUT).")
    return BuildOutcome(ok, cmd, lines)


# --------------------------------------------------------------------------
# What was checked
# --------------------------------------------------------------------------


def sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _shown(path: Path) -> str:
    """A path relative to the working directory when possible, so reports read cleanly."""
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def implementation_record(source: DriverSource | None, project_dir: Path, name: str) -> dict[str, Any]:
    if source is None:
        driver_src = project_dir / "src" / f"{name}_resmgr.c"
        return {"kind": "generated",
                "files": [{"path": _shown(driver_src), "sha256": sha256_file(driver_src)}]}
    return {
        "kind": "hand-written",
        "build": "makefile" if source.is_makefile else "qcc",
        "files": [{"path": _shown(p), "sha256": sha256_file(p)} for p in source.source_files()],
        "cflags": source.cflags,
        "args": source.args,
    }


def test_client_record(project_dir: Path, name: str) -> dict[str, Any]:
    return {
        "source_sha256": sha256_file(project_dir / "test" / f"{name}_test.c"),
        "binary_sha256": sha256_file(project_dir / "bin" / f"{name}_test"),
    }


def certificate(report: dict[str, Any]) -> dict[str, Any]:
    """The conformance certificate: what was checked, where, and the verdict (spec §6.4)."""
    tests = report.get("tests") or {}
    counts = {k: int(tests.get(k, 0)) for k in ("passed", "failed", "skipped")}
    target = report.get("target") or {}
    return {
        "format": "resmgr-studio-certificate/1",
        "tool": f"resmgr-studio {__version__}",
        "issued_at": report.get("started_at"),
        "run_id": report.get("run_id"),
        "device": {"name": report.get("name"), "path": report.get("path")},
        "contract": report.get("contract"),
        "implementation": report.get("implementation"),
        "test_client": report.get("test_client"),
        "target": {"system": target.get("system"), "release": target.get("release"), "arch": target.get("arch")},
        "verdict": report.get("result"),
        "statement": _statement(report),
        "checks": counts,
        "coverage": report.get("coverage_summary"),
    }


def _statement(report: dict[str, Any]) -> str:
    name, result = report.get("name") or "the driver", report.get("result")
    if result == "pass":
        return (f"This {name} driver met every check derived from the contract on "
                f"{(report.get('target') or {}).get('system', 'QNX')} {(report.get('target') or {}).get('release', '')}"
                .rstrip() + ". This verifies it against the declared contract; it does not prove the driver correct.")
    if result == "fail":
        return f"This {name} driver broke the contract: see the failed checks."
    return f"The check of this {name} driver did not complete: {report.get('error') or 'see the report'}."


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# JUnit XML
# --------------------------------------------------------------------------


def junit_xml(report: dict[str, Any]) -> str:
    """The checks as JUnit XML, one test case per check, so a contract can gate CI."""
    name = report.get("name") or "device"
    spec = report.get("spec") or ""
    checks = ((report.get("tests") or {}).get("checks")) or []
    suite = ET.Element("testsuite", name=f"resmgr-contract.{name}")
    failures = skipped = errors = 0
    total_ms = 0.0
    for c in checks:
        ms = float(c.get("ms") or 0.0)
        total_ms += ms
        case = ET.SubElement(suite, "testcase", classname=f"{name}.{c.get('group') or 'checks'}",
                             name=c.get("check", ""), time=f"{ms / 1000:.4f}")
        where = f"{spec}:{c['contract_line']}" if c.get("contract_line") else spec
        if c.get("status") == "fail":
            failures += 1
            msg = f"expected {c.get('expected')!r}, got {c.get('actual')!r}"
            el = ET.SubElement(case, "failure", message=msg, type="ContractViolation")
            el.text = "\n".join(filter(None, [msg, c.get("detail"), f"contract: {c.get('contract')} ({where})"]))
        elif c.get("status") == "skip":
            skipped += 1
            ET.SubElement(case, "skipped", message=c.get("detail") or "skipped")
    if report.get("result") == "error" or (report.get("result") == "fail" and not checks):
        errors += 1
        stage = report.get("failed_stage") or "run"
        case = ET.SubElement(suite, "testcase", classname=f"{name}.pipeline", name=stage, time="0")
        el = ET.SubElement(case, "error", message=report.get("error") or f"{stage} failed")
        el.text = report.get("hint") or ""
    suite.set("tests", str(len(checks) + errors))
    suite.set("failures", str(failures))
    suite.set("errors", str(errors))
    suite.set("skipped", str(skipped))
    suite.set("time", f"{total_ms / 1000:.4f}")
    ET.indent(suite)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(suite, encoding="unicode") + "\n"
