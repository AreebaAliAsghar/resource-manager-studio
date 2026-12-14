"""Tests for the dashboard API (spec §8.2), using the fake QNX from test_pipeline.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from resmgr_studio.pipeline import PLANS
from resmgr_studio.server import app as app_module
from resmgr_studio.server.app import create_app
from resmgr_studio.target import CommandResult, TargetConfig, TargetUnreachable
from test_pipeline import FakeQnxTransport, qnx  # noqa: F401  (qnx is a fixture)

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
THERMO = (EXAMPLES / "thermo.yaml").read_text(encoding="utf-8")


@pytest.fixture
def client(qnx):  # noqa: F811
    app = create_app(output_dir=qnx.out, target_config=qnx.config, transport_factory=qnx.factory)
    with TestClient(app) as c:
        yield c


def follow(client: TestClient, run_id: str, last_event_id: int | None = None) -> tuple[list[dict], dict]:
    """Read a run's SSE stream to the end. Returns (events, end summary)."""
    headers = {"Last-Event-ID": str(last_event_id)} if last_event_id is not None else {}
    events: list[dict] = []
    end: dict = {}
    kind = "message"
    with client.stream("GET", f"/api/runs/{run_id}/events", headers=headers) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("event: "):
                kind = line[len("event: "):]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: "):])
                if kind == "end":
                    end = data
                    break
                events.append(data)
                kind = "message"
    return events, end


# --------------------------------------------------------------------------
# Basics
# --------------------------------------------------------------------------


def test_health(client: TestClient) -> None:
    body = client.get("/api/health").json()
    assert body["ok"] is True and body["busy"] is False


def test_schema_is_the_device_spec_schema(client: TestClient) -> None:
    schema = client.get("/api/schema").json()
    assert schema["title"] == "ResMgr Studio device specification"
    assert "state" in schema["properties"]


def test_templates(client: TestClient) -> None:
    listed = client.get("/api/templates").json()
    assert [t["name"] for t in listed] == ["thermo", "doorlock", "led", "blank"]
    assert all(t["description"] for t in listed)
    thermo = client.get("/api/templates/thermo").json()
    assert thermo["yaml"] == THERMO
    missing = client.get("/api/templates/toaster")
    assert missing.status_code == 404
    assert "Choose from" in missing.json()["detail"]


def test_root_explains_when_the_dashboard_is_not_built(client: TestClient) -> None:
    body = client.get("/").json()
    assert body["docs"] == "/docs"


def test_built_dashboard_is_served(qnx, tmp_path: Path) -> None:  # noqa: F811
    site = tmp_path / "dist"
    site.mkdir()
    (site / "index.html").write_text("<h1>ResMgr Studio</h1>", encoding="utf-8")
    app = create_app(output_dir=qnx.out, target_config=qnx.config, transport_factory=qnx.factory, static_dir=site)
    with TestClient(app) as c:
        assert "ResMgr Studio" in c.get("/").text
        assert c.get("/api/health").json()["ok"]


# --------------------------------------------------------------------------
# Spec tools
# --------------------------------------------------------------------------


def test_validate_a_good_spec(client: TestClient) -> None:
    body = client.post("/api/spec/validate", json={"yaml": THERMO}).json()
    assert body["valid"] is True
    assert body["spec"] == {"name": "thermo", "path": "/dev/thermo", "description": body["spec"]["description"],
                            "state_fields": 2, "commands": 3, "read_only": False, "write_target": "temperature"}


def test_validate_reports_every_issue_with_its_path(client: TestClient) -> None:
    body = client.post("/api/spec/validate", json={"yaml": THERMO.replace("name: thermo", "name: Thermo")}).json()
    assert body["valid"] is False
    assert any(i["path"] == "name" for i in body["issues"])


def test_validate_handles_broken_yaml(client: TestClient) -> None:
    body = client.post("/api/spec/validate", json={"yaml": "name: [unclosed"}).json()
    assert body["valid"] is False and body["issues"]


def test_oversized_specs_are_refused(client: TestClient) -> None:
    response = client.post("/api/spec/validate", json={"yaml": "#" * (65 * 1024)})
    assert response.status_code == 413


def test_generate_returns_every_file(client: TestClient) -> None:
    body = client.post("/api/generate", json={"yaml": THERMO}).json()
    assert body["name"] == "thermo"
    assert set(body["files"]) == {"Makefile", "README.md", "spec.yaml", "src/thermo_devctl.h",
                                  "src/thermo_resmgr.c", "test/thermo_test.c"}
    assert "resmgr_attach" in body["files"]["src/thermo_resmgr.c"]


def test_generate_refuses_an_invalid_spec(client: TestClient) -> None:
    response = client.post("/api/generate", json={"yaml": "name: x\n"})
    assert response.status_code == 422
    assert response.json()["issues"]


# --------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------


def test_a_run_can_be_followed_live_to_its_report(client: TestClient) -> None:
    started = client.post("/api/runs", json={"yaml": THERMO})
    assert started.status_code == 202
    run = started.json()
    assert run["name"] == "thermo" and run["status"] in ("queued", "running")

    events, end = follow(client, run["run_id"])
    assert events[0]["stage"] == "queue" and events[0]["status"] == "queued"
    stages = [e["stage"] for e in events if e["status"] == "started"]
    assert stages == list(PLANS["run"])
    checks = [e["check"]["check"] for e in events if e["status"] == "check"]
    assert checks == ["path_exists", "read_initial"]
    assert [e["seq"] for e in events] == list(range(len(events)))
    assert all(e["run_id"] == run["run_id"] for e in events)
    assert end["result"] == "pass" and end["passed"] == 2 and end["total"] == 2

    final = client.get(f"/api/runs/{run['run_id']}").json()
    assert final["status"] == "finished"
    assert final["report"]["result"] == "pass"
    assert [s["status"] for s in final["report"]["stages"]] == ["passed"] * len(PLANS["run"])

    download = client.get(f"/api/runs/{run['run_id']}/report.json")
    assert download.status_code == 200
    assert "attachment" in download.headers["content-disposition"]
    assert download.json()["tests"]["passed"] == 2


def test_an_invalid_spec_run_reports_the_problems(client: TestClient) -> None:
    run = client.post("/api/runs", json={"yaml": "name: Thermo\npath: /dev/thermo\n"}).json()
    _events, end = follow(client, run["run_id"])
    assert end["result"] == "error" and end["exit_code"] == 2
    report = client.get(f"/api/runs/{run['run_id']}").json()["report"]
    assert report["failed_stage"] == "validate"
    assert report["spec_issues"]


def test_failing_checks_are_a_fail(client: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_TEST_MODE", "fail")
    run = client.post("/api/runs", json={"yaml": THERMO}).json()
    events, end = follow(client, run["run_id"])
    assert end["result"] == "fail" and end["exit_code"] == 1
    failed = [e["check"] for e in events if e["status"] == "check" and e["check"]["status"] == "fail"]
    assert failed[0]["check"] == "read_initial" and failed[0]["expected"] == "22"


def test_runs_queue_and_execute_one_at_a_time(client: TestClient) -> None:
    first = client.post("/api/runs", json={"yaml": THERMO}).json()
    second = client.post("/api/runs", json={"yaml": (EXAMPLES / "led.yaml").read_text(encoding="utf-8")}).json()
    first_events, first_end = follow(client, first["run_id"])
    second_events, second_end = follow(client, second["run_id"])
    assert first_end["result"] == second_end["result"] == "pass"
    queued = second_events[0]
    assert queued["status"] == "queued" and queued["position"] in (1, 2)
    first_done = next(e["ts"] for e in first_events if e["status"] == "finished")
    second_began = next(e["ts"] for e in second_events if e["status"] == "started")
    assert second_began >= first_done  # never overlapping on the target

    listed = client.get("/api/runs").json()
    assert [r["run_id"] for r in listed[:2]] == [second["run_id"], first["run_id"]]


def test_a_stream_can_resume_after_a_given_event(client: TestClient) -> None:
    run = client.post("/api/runs", json={"yaml": THERMO}).json()
    everything, _ = follow(client, run["run_id"])
    rest, end = follow(client, run["run_id"], last_event_id=4)
    assert [e["seq"] for e in rest] == list(range(5, len(everything)))
    assert end["result"] == "pass"


def test_test_command_without_a_build(client: TestClient) -> None:
    run = client.post("/api/runs", json={"yaml": THERMO, "command": "test"}).json()
    _events, end = follow(client, run["run_id"])
    assert end["exit_code"] == 3


def test_bad_run_requests(client: TestClient) -> None:
    assert client.post("/api/runs", json={"yaml": THERMO, "command": "deploy"}).status_code == 400
    assert client.post("/api/runs", json={}).status_code == 422
    assert client.get("/api/runs/r_nope").status_code == 404
    assert client.get("/api/runs/r_nope/events").status_code == 404


def test_report_is_not_available_before_the_run_finishes(client: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_TEST_MODE", "hang")  # keeps the run busy for the test timeout
    run = client.post("/api/runs", json={"yaml": THERMO}).json()
    assert client.get(f"/api/runs/{run['run_id']}/report.json").status_code == 409
    follow(client, run["run_id"])


def test_one_bad_run_does_not_stop_the_queue(client: TestClient, monkeypatch) -> None:
    calls = {"n": 0}
    real = client.app.state.runs._pipeline_factory

    def flaky(*args):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return real(*args)

    monkeypatch.setattr(client.app.state.runs, "_pipeline_factory", flaky)
    first = client.post("/api/runs", json={"yaml": THERMO}).json()
    second = client.post("/api/runs", json={"yaml": THERMO}).json()
    _e, first_end = follow(client, first["run_id"])
    _e, second_end = follow(client, second["run_id"])
    assert first_end["status"] == "finished" and first_end["result"] is None
    assert second_end["result"] == "pass"


# --------------------------------------------------------------------------
# Target status
# --------------------------------------------------------------------------


def test_target_status_is_cached(qnx, monkeypatch) -> None:  # noqa: F811
    calls = {"n": 0}

    class Counting(FakeQnxTransport):
        def run(self, script, timeout=None):
            if script.startswith("uname"):
                calls["n"] += 1
            return super().run(script, timeout)

    app = create_app(output_dir=qnx.out, target_config=qnx.config, transport_factory=lambda c: Counting(qnx.devices.parent))
    with TestClient(app) as c:
        first = c.get("/api/target").json()
        c.get("/api/target")
        assert calls["n"] == 1
        c.get("/api/target?refresh=true")
        assert calls["n"] == 2
    assert first["connected"] is True
    assert first["release"] == "8.0.0" and first["address"] == "root@127.0.0.1:2222"


def test_target_status_when_unreachable(qnx) -> None:  # noqa: F811
    class Down(FakeQnxTransport):
        def run(self, script, timeout=None) -> CommandResult:
            raise TargetUnreachable("Cannot reach the target at 127.0.0.1:2222.", "Start it with scripts/qnx-vm/start-vm.sh")

    app = create_app(output_dir=qnx.out, target_config=qnx.config, transport_factory=lambda c: Down(qnx.devices.parent))
    with TestClient(app) as c:
        body = c.get("/api/target").json()
    assert body["connected"] is False
    assert "start-vm.sh" in body["hint"]


def test_target_status_with_bad_settings(qnx, tmp_path: Path) -> None:  # noqa: F811
    cfg = tmp_path / "target.yaml"
    cfg.write_text("port: nope\n", encoding="utf-8")
    app = create_app(output_dir=qnx.out, target_config_path=cfg, transport_factory=qnx.factory)
    with TestClient(app) as c:
        body = c.get("/api/target").json()
    assert body["connected"] is False and "port" in body["error"]


def test_specs_are_stored_inside_the_output_folder(client: TestClient, qnx) -> None:  # noqa: F811
    run = client.post("/api/runs", json={"yaml": THERMO}).json()
    follow(client, run["run_id"])
    stored = list((qnx.out / "runs" / "specs").glob("*.yaml"))
    assert [p.stem for p in stored] == [run["run_id"]]
    assert stored[0].read_text(encoding="utf-8") == THERMO


def test_module_constants_are_sane() -> None:
    assert app_module.MAX_SPEC_BYTES == 64 * 1024
    assert TargetConfig().test_timeout_s == 20


# --------------------------------------------------------------------------
# Hand-written drivers and the fault lab (spec §10)
# --------------------------------------------------------------------------

DRIVER_C = (EXAMPLES / "handwritten" / "thermo" / "thermo_driver.c").read_text(encoding="utf-8")


def test_reference_driver_lists_its_bugs(client: TestClient) -> None:
    refs = client.get("/api/drivers/reference").json()
    thermo = next(r for r in refs if r["contract"] == "thermo")
    assert thermo["files"]["thermo_driver.c"] == DRIVER_C
    assert [b["flag"] for b in thermo["bugs"]] == ["BUG_RANGE", "BUG_ERRNO", "BUG_SHORT_CRASH", "BUG_HANG"]


def test_a_hand_written_driver_is_checked(client: TestClient, qnx) -> None:  # noqa: F811
    started = client.post("/api/runs", json={"yaml": THERMO, "driver": {
        "files": {"thermo_driver.c": DRIVER_C}, "bugs": ["BUG_RANGE"]}})
    assert started.status_code == 202, started.text
    run = started.json()
    assert run["driver"] == "hand-written" and run["bugs"] == ["BUG_RANGE"]
    _, end = follow(client, run["run_id"])
    assert end["result"] == "pass"  # the fake target passes everything
    report = client.get(f"/api/runs/{run['run_id']}").json()["report"]
    assert report["command"] == "check"
    assert report["implementation"]["kind"] == "hand-written"
    assert report["implementation"]["cflags"] == "-DBUG_RANGE"
    assert any("-DBUG_RANGE" in line for line in report["build_log"])
    # The source was stored under the server's own output folder.
    assert (qnx.out / "runs" / "drivers" / run["run_id"] / "thermo_driver.c").read_text() == DRIVER_C


@pytest.mark.parametrize("driver,status,words", [
    ({"files": {}}, 400, "at least one"),
    ({"files": {"../evil.c": "x"}}, 400, "not an allowed file name"),
    ({"files": {"driver.sh": "x"}}, 400, "not an allowed file name"),
    ({"files": {"only.h": "x"}}, 400, "at least one .c file"),
    ({"files": {"d.c": "x"}, "bugs": ["-O0 -fplugin=evil"]}, 400, "Unknown bug flag"),
    ({"files": {"d.c": "x" * (257 * 1024)}}, 413, "256 KB"),
])
def test_driver_requests_are_checked(client: TestClient, driver: dict, status: int, words: str) -> None:
    response = client.post("/api/runs", json={"yaml": THERMO, "driver": driver})
    assert response.status_code == status
    assert words in response.json()["detail"]
