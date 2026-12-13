"""The `resmgr` command-line tool (spec §6).

Commands are added step by step, following docs/implementation-plan.md.
"""

from typing import Annotated, Optional

import typer
from rich.console import Console

from resmgr_studio import __version__

app = typer.Typer(
    name="resmgr",
    help="Describe a device and get a working, tested QNX resource manager.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


def _show_version(value: bool) -> None:
    if value:
        console.print(f"ResMgr Studio [bold]{__version__}[/bold]")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        Optional[bool],
        typer.Option(
            "--version",
            "-V",
            help="Show the version and exit.",
            callback=_show_version,
            is_eager=True,
        ),
    ] = None,
) -> None:
    """Describe a device and get a working, tested QNX resource manager."""
