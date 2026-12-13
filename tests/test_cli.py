from pathlib import Path

from typer.testing import CliRunner

from resmgr_studio import __version__
from resmgr_studio.cli import app
from resmgr_studio.exit_codes import ExitCode

runner = CliRunner()
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_version_flag_prints_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert "Usage" in result.output


def test_validate_examples_succeeds() -> None:
    files = [str(p) for p in sorted(EXAMPLES.glob("*.yaml"))]
    result = runner.invoke(app, ["validate", *files])
    assert result.exit_code == ExitCode.OK, result.output
    assert result.output.count("✓") == 3


def test_validate_invalid_spec_exits_2(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text((EXAMPLES / "thermo.yaml").read_text().replace("field: threshold", "field: treshold", 1))
    result = runner.invoke(app, ["validate", str(bad)])
    assert result.exit_code == ExitCode.INVALID_SPEC
    assert "Did you mean 'threshold'" in result.output


def test_validate_json_output(tmp_path: Path) -> None:
    result = runner.invoke(app, ["validate", "--json", str(EXAMPLES / "thermo.yaml")])
    assert result.exit_code == 0
    assert '"valid": true' in result.output


def test_init_creates_valid_spec(tmp_path: Path) -> None:
    result = runner.invoke(app, ["init", "fridge", "--template", "thermo", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    created = tmp_path / "fridge.yaml"
    text = created.read_text()
    assert "name: fridge" in text and "path: /dev/fridge" in text
    assert runner.invoke(app, ["validate", str(created)]).exit_code == 0


def test_init_rejects_bad_name(tmp_path: Path) -> None:
    result = runner.invoke(app, ["init", "My Device", "-o", str(tmp_path)])
    assert result.exit_code == ExitCode.INVALID_SPEC


def test_init_refuses_to_overwrite(tmp_path: Path) -> None:
    assert runner.invoke(app, ["init", "fridge", "-o", str(tmp_path)]).exit_code == 0
    assert runner.invoke(app, ["init", "fridge", "-o", str(tmp_path)]).exit_code == ExitCode.INVALID_SPEC
    assert runner.invoke(app, ["init", "fridge", "-o", str(tmp_path), "--force"]).exit_code == 0
