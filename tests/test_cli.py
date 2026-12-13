from typer.testing import CliRunner

from resmgr_studio import __version__
from resmgr_studio.cli import app

runner = CliRunner()


def test_version_flag_prints_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert "resmgr" in result.output.lower() or "usage" in result.output.lower()
