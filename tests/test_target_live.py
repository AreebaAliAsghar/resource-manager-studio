"""End-to-end checks against a real QNX target. Skipped unless asked for.

Run with the VM started (scripts/qnx-vm/start-vm.sh) and the QNX environment sourced:

    source ~/qnx800/qnxsdp-env.sh
    RESMGR_LIVE_TARGET=1 pytest tests/test_target_live.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from resmgr_studio.generator import generate, write_project
from resmgr_studio.spec import load_spec
from resmgr_studio.target import SshTransport, TargetRunner, load_target_config

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

pytestmark = [
    pytest.mark.skipif(os.environ.get("RESMGR_LIVE_TARGET") != "1", reason="set RESMGR_LIVE_TARGET=1 to run"),
    pytest.mark.skipif(shutil.which("qcc") is None, reason="qcc not on PATH; source qnxsdp-env.sh"),
]


@pytest.fixture(scope="module")
def runner() -> TargetRunner:
    cfg = load_target_config()
    r = TargetRunner(cfg, SshTransport(cfg))
    r.check()
    return r


@pytest.mark.parametrize("example", ["thermo", "doorlock", "led"])
def test_example_passes_on_qnx(runner: TargetRunner, example: str, tmp_path: Path) -> None:
    spec = load_spec(EXAMPLES / f"{example}.yaml")
    write_project(generate(spec), tmp_path)
    build = subprocess.run(["make", "-s"], cwd=tmp_path, capture_output=True, text=True)
    assert build.returncode == 0, build.stderr

    run = runner.run_device(tmp_path, spec.name, spec.path)
    assert run.error is None, run.error
    assert run.test is not None and run.test.report.ok, run.test.report.failures if run.test else None
    assert run.stop is not None and run.stop.was_running and not run.stop.forced
