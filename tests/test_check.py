"""Tests for checking a hand-written driver (spec §6): `resmgr check` and `resmgr contract`.

These use the same stand-ins as test_pipeline.py: a fake qcc that writes small
shell scripts, and a local "target". The real reference driver is checked on
QNX by scripts/reliability_check.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from typer.testing import CliRunner

from resmgr_studio.cli import app
from resmgr_studio.exit_codes import ExitCode
from resmgr_studio.generator import check_project, contract_files
from resmgr_studio.handwritten import DriverSource, DriverSourceError, certificate, junit_xml, sha256_file
from resmgr_studio.pipeline import PLANS, Pipeline
from resmgr_studio.spec import load_spec
from test_pipeline import EXAMPLES, cli_qnx, qnx  # noqa: F401  (fixtures)

REFERENCE = EXAMPLES / "handwritten" / "thermo"
DRIVER_C = REFERENCE / "thermo_driver.c"
cli = CliRunner()


# --------------------------------------------------------------------------
# The --driver argument
# --------------------------------------------------------------------------


def test_driver_source_accepts_c_files_and_a_makefile_dir() -> None:
    assert not DriverSource([DRIVER_C]).is_makefile
    assert DriverSource([REFERENCE]).is_makefile


@pytest.mark.parametrize("paths,words", [
    ([], "--driver"),
    ([Path("no/such/file.c")], "does not exist"),
    ([EXAMPLES / "thermo.yaml"], "not a .c file"),
    ([REFERENCE, DRIVER_C], "not both"),
    ([EXAMPLES], "has no Makefile"),
])
def test_bad_driver_arguments_are_explained(paths: list[Path], words: str) -> None:
    with pytest.raises(DriverSourceError, match=words):
        DriverSource(paths)


def test_cflags_and_args_are_split_like_a_shell() -> None:
    s = DriverSource([DRIVER_C], cflags='-DBUG_RANGE -DNAME="a b"', args="-v --mode 'x y'")
    assert s.cflag_list == ["-DBUG_RANGE", "-DNAME=a b"]
    assert s.arg_list == ["-v", "--mode", "x y"]


def test_pipeline_check_needs_a_driver() -> None:
    with pytest.raises(ValueError):
        Pipeline(EXAMPLES / "thermo.yaml", "check")
    with pytest.raises(ValueError):
        Pipeline(EXAMPLES / "thermo.yaml", "run", driver=DriverSource([DRIVER_C]))


# --------------------------------------------------------------------------
# What is generated for a hand-written driver
# --------------------------------------------------------------------------


def test_check_project_has_no_generated_driver() -> None:
    files = check_project(load_spec(EXAMPLES / "thermo.yaml"))
    assert "src/thermo_resmgr.c" not in files
    assert {"src/thermo_devctl.h", "test/thermo_test.c", "Makefile", "CONTRACT.md"} <= set(files)


def test_contract_files_list_every_promise_and_check() -> None:
    files = contract_files(load_spec(EXAMPLES / "thermo.yaml"))
    assert set(files) == {"thermo_devctl.h", "CONTRACT.md"}
    md = files["CONTRACT.md"]
    assert "`/dev/thermo`" in md and "-40 to 125 (declared range)" in md
    for check in ("write_above_max", "robust_short_SET_THRESHOLD", "robust_concurrent"):
        assert f"`{check}`" in md
    assert "THERMO_DCMD_SET_THRESHOLD" in md


def test_the_test_client_is_identical_for_generated_and_hand_written() -> None:
    from resmgr_studio.generator import generate

    spec = load_spec(EXAMPLES / "thermo.yaml")
    assert check_project(spec)["test/thermo_test.c"] == generate(spec)["test/thermo_test.c"]


# --------------------------------------------------------------------------
# The check pipeline (fake QNX)
# --------------------------------------------------------------------------


def test_check_passes_and_records_what_was_checked(qnx) -> None:
    junit = qnx.out / "junit.xml"
    result = qnx.pipeline("thermo", "check", driver=DriverSource([DRIVER_C]), junit_path=junit).run()
    assert result.ok, (result.failed_stage, result.error)
    assert [s.stage for s in result.stages] == list(PLANS["check"])

    project = qnx.out / "thermo-check"
    report = json.loads((project / "report.json").read_text())
    assert report["command"] == "check"
    impl = report["implementation"]
    assert impl["kind"] == "hand-written" and impl["build"] == "qcc"
    assert impl["files"][0]["sha256"] == sha256_file(DRIVER_C)
    assert report["contract"]["sha256"] and report["test_client"]["source_sha256"]

    cert = json.loads((project / "certificate.json").read_text())
    assert cert["verdict"] == "pass" and cert["checks"]["passed"] == 2
    assert cert["contract"] == report["contract"] and cert["implementation"] == impl
    assert "does not prove" in cert["statement"]

    suite = ET.parse(junit).getroot()
    assert suite.get("tests") == "2" and suite.get("failures") == "0"


def test_check_and_run_use_the_same_test_client(qnx) -> None:
    generated = qnx.pipeline("thermo", "run").run()
    checked = qnx.pipeline("thermo", "check", driver=DriverSource([DRIVER_C])).run()
    assert generated.ok and checked.ok
    assert generated.test_client["source_sha256"] == checked.test_client["source_sha256"]
    assert generated.implementation["kind"] == "generated"
    # The two builds live apart, so neither overwrites the other's driver.
    assert (qnx.out / "thermo" / "src" / "thermo_resmgr.c").is_file()
    assert not (qnx.out / "thermo-check" / "src" / "thermo_resmgr.c").exists()


def test_check_with_a_makefile_dir(qnx) -> None:
    result = qnx.pipeline("thermo", "check", driver=DriverSource([REFERENCE], cflags="-DBUG_RANGE")).run()
    assert result.ok, (result.failed_stage, result.error)
    assert any("make -C" in line and "EXTRA_CFLAGS=-DBUG_RANGE" in line for line in result.build_log)
    assert result.implementation["build"] == "makefile"
    assert {Path(f["path"]).name for f in result.implementation["files"]} >= {"thermo_driver.c", "Makefile"}


def test_driver_arguments_reach_the_driver(qnx) -> None:
    result = qnx.pipeline("thermo", "check", driver=DriverSource([DRIVER_C], args="-v 'two words'")).run()
    assert result.ok
    assert "args: <-v> <two words>" in result.driver_log


def test_a_driver_that_ignores_sigterm_gets_a_note_not_a_failure(qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_DRIVER_MODE", "stubborn")
    result = qnx.pipeline("thermo", "check", driver=DriverSource([DRIVER_C])).run()
    assert result.ok
    assert any("did not exit on SIGTERM" in n for n in result.notes)


def test_a_driver_build_failure_exits_3(qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_QCC_MODE", "error")
    junit = qnx.out / "junit.xml"
    result = qnx.pipeline("thermo", "check", driver=DriverSource([DRIVER_C]), junit_path=junit).run()
    assert result.exit_code == ExitCode.BUILD_FAILED
    suite = ET.parse(junit).getroot()
    assert suite.get("errors") == "1"


def test_failing_checks_fail_the_certificate(qnx, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_TEST_MODE", "fail")
    junit = qnx.out / "junit.xml"
    result = qnx.pipeline("thermo", "check", driver=DriverSource([DRIVER_C]), junit_path=junit).run()
    assert result.exit_code == ExitCode.TESTS_FAILED
    cert = json.loads(Path(result.certificate_path).read_text())
    assert cert["verdict"] == "fail" and cert["checks"]["failed"] == 1
    suite = ET.parse(junit).getroot()
    assert suite.get("failures") == "1"
    assert suite.find("testcase[@name='read_initial']/failure") is not None


# --------------------------------------------------------------------------
# JUnit and certificate details
# --------------------------------------------------------------------------


def test_junit_names_the_contract_line() -> None:
    report = {"name": "thermo", "spec": "examples/thermo.yaml", "result": "fail", "tests": {"checks": [
        {"check": "write_above_max", "group": "range", "status": "fail", "expected": "EINVAL; 125",
         "actual": "EOK; 126", "detail": "", "ms": 1.5, "contract": "state[0].max", "contract_line": 16},
        {"check": "robust_concurrent", "group": "robustness", "status": "skip", "detail": "driver not running"},
    ]}}
    suite = ET.fromstring(junit_xml(report))
    failure = suite.find("testcase[@name='write_above_max']/failure")
    assert failure is not None and "examples/thermo.yaml:16" in failure.text
    assert suite.find("testcase[@name='robust_concurrent']/skipped") is not None
    assert suite.get("failures") == "1" and suite.get("skipped") == "1"


def test_certificate_for_an_incomplete_run() -> None:
    cert = certificate({"name": "thermo", "result": "error", "error": "Your driver did not build."})
    assert cert["verdict"] == "error" and "did not complete" in cert["statement"]


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def test_cli_contract_writes_header_and_contract_md(tmp_path: Path) -> None:
    result = cli.invoke(app, ["contract", str(EXAMPLES / "thermo.yaml"), "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "thermo_devctl.h").is_file() and (tmp_path / "CONTRACT.md").is_file()
    assert "resmgr check" in result.output


def test_cli_check_passes(cli_qnx) -> None:
    junit = cli_qnx.out / "j.xml"
    result = cli.invoke(app, ["check", str(EXAMPLES / "thermo.yaml"), "--driver", str(DRIVER_C),
                              "-o", str(cli_qnx.out), "--junit", str(junit)])
    assert result.exit_code == 0, result.output
    assert "PASS thermo (your driver): 2/2 checks passed" in result.output
    assert "Certificate:" in result.output and junit.is_file()


def test_cli_check_rejects_a_bad_driver_argument(cli_qnx) -> None:
    result = cli.invoke(app, ["check", str(EXAMPLES / "thermo.yaml"), "--driver", str(EXAMPLES / "thermo.yaml")])
    assert result.exit_code == ExitCode.BUILD_FAILED
    assert "not a .c file" in result.output
