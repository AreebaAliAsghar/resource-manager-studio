"""The `resmgr` command-line tool (spec §6).

Commands are added step by step, following docs/implementation-plan.md.
"""

from __future__ import annotations

import json
import re
from enum import Enum
from importlib import resources
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from resmgr_studio import __version__
from resmgr_studio.exit_codes import ExitCode
from resmgr_studio.spec import DeviceSpec, SpecError, load_spec
from resmgr_studio.spec.models import NAME_PATTERN

app = typer.Typer(
    name="resmgr",
    help="Contract testing for QNX resource managers: generate a driver from a contract, or check your own.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode="rich",
)
console = Console()
err_console = Console(stderr=True)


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
    """Contract testing for QNX resource managers: generate a driver from a contract, or check your own."""


# --------------------------------------------------------------------------
# resmgr init
# --------------------------------------------------------------------------


class Template(str, Enum):
    thermo = "thermo"
    doorlock = "doorlock"
    led = "led"
    blank = "blank"


def _starter_text(template: Template) -> str:
    return resources.files("resmgr_studio.spec").joinpath("starters", f"{template.value}.yaml").read_text("utf-8")


@app.command()
def init(
    name: Annotated[str, typer.Argument(help="Device name, e.g. [bold]thermo[/bold]. Also used for the /dev path.")],
    template: Annotated[
        Template, typer.Option("--template", "-t", help="Starter to copy.")
    ] = Template.blank,
    output_dir: Annotated[
        Path, typer.Option("--output-dir", "-o", help="Folder to write <name>.yaml into.")
    ] = Path("."),
    force: Annotated[bool, typer.Option("--force", "-f", help="Overwrite an existing file.")] = False,
) -> None:
    """Create a starter device spec."""
    if not re.fullmatch(NAME_PATTERN, name):
        err_console.print(
            f"[red]✗[/red] '{name}' is not a valid device name. Use 2–24 lowercase letters, digits "
            "or '_', starting with a letter (e.g. [bold]thermo[/bold], [bold]door_lock[/bold])."
        )
        raise typer.Exit(ExitCode.INVALID_SPEC)

    target = output_dir / f"{name}.yaml"
    if target.exists() and not force:
        err_console.print(f"[red]✗[/red] {target} already exists. Use [bold]--force[/bold] to overwrite it.")
        raise typer.Exit(ExitCode.INVALID_SPEC)

    text = _starter_text(template)
    text = re.sub(r"(?m)^name: .*$", f"name: {name}", text, count=1)
    text = re.sub(r"(?m)^path: .*$", f"path: /dev/{name}", text, count=1)

    output_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    console.print(f"[green]✓[/green] Created [bold]{target}[/bold] from the [bold]{template.value}[/bold] starter.")
    console.print(f"  Next: edit it, then run [bold]resmgr validate {target}[/bold]")


# --------------------------------------------------------------------------
# resmgr validate
# --------------------------------------------------------------------------


def _summary(spec: DeviceSpec) -> str:
    fields = len(spec.state)
    cmds = len(spec.commands)
    access = "read-only" if spec.is_read_only else f"writes → {spec.write_target.name}"  # type: ignore[union-attr]
    return (
        f"{spec.name} → {spec.path} · {fields} state field{'s' if fields != 1 else ''} · "
        f"{cmds} command{'s' if cmds != 1 else ''} · {access}"
    )


@app.command()
def validate(
    specs: Annotated[list[Path], typer.Argument(help="One or more spec files.")],
    json_output: Annotated[bool, typer.Option("--json", help="Print machine-readable results.")] = False,
) -> None:
    """Check device specs and explain any problems."""
    results = []
    all_ok = True
    for path in specs:
        try:
            spec = load_spec(path)
        except SpecError as err:
            all_ok = False
            results.append({"file": str(path), "valid": False, "issues": [i.to_dict() for i in err.issues]})
            if not json_output:
                n = len(err.issues)
                console.print(f"[red]✗[/red] [bold]{path}[/bold] — {n} problem{'s' if n != 1 else ''}")
                for issue in err.issues:
                    where = f"[cyan]{issue.path}[/cyan]: " if issue.path else ""
                    console.print(f"    {where}{issue.message}", highlight=False, soft_wrap=True)
        else:
            results.append({"file": str(path), "valid": True, "name": spec.name, "path": spec.path})
            if not json_output:
                console.print(f"[green]✓[/green] [bold]{path}[/bold]  {_summary(spec)}", highlight=False, soft_wrap=True)

    if json_output:
        print(json.dumps({"valid": all_ok, "results": results}, indent=2))
    if not all_ok:
        raise typer.Exit(ExitCode.INVALID_SPEC)


# --------------------------------------------------------------------------
# resmgr generate
# --------------------------------------------------------------------------


def _load_or_exit(spec_path: Path) -> DeviceSpec:
    try:
        return load_spec(spec_path)
    except SpecError as err:
        n = len(err.issues)
        err_console.print(f"[red]✗[/red] [bold]{spec_path}[/bold] — {n} problem{'s' if n != 1 else ''}")
        for issue in err.issues:
            where = f"[cyan]{issue.path}[/cyan]: " if issue.path else ""
            err_console.print(f"    {where}{issue.message}", highlight=False, soft_wrap=True)
        raise typer.Exit(ExitCode.INVALID_SPEC) from err


@app.command()
def generate(
    spec_path: Annotated[Path, typer.Argument(metavar="SPEC", help="The device spec to generate from.")],
    output: Annotated[
        Path, typer.Option("--output", "-o", help="Parent folder; files go into <output>/<name>/.")
    ] = Path("build"),
    json_output: Annotated[bool, typer.Option("--json", help="Print machine-readable results.")] = False,
) -> None:
    """Generate the QNX resource manager project for a spec."""
    from resmgr_studio.generator import generate as render_project
    from resmgr_studio.generator import write_project

    spec = _load_or_exit(spec_path)
    files = render_project(spec, spec_path.read_text(encoding="utf-8"))
    out_dir = output / spec.name
    write_project(files, out_dir)

    if json_output:
        print(json.dumps({"name": spec.name, "output": str(out_dir), "files": sorted(files)}, indent=2))
        return
    console.print(f"[green]✓[/green] Generated [bold]{spec.name}[/bold] → {out_dir}/", highlight=False)
    for rel, content in files.items():
        lines = content.count("\n")
        console.print(f"    {rel:<28} {lines:>4} lines", highlight=False)
    console.print(f"  Next: [bold]cd {out_dir} && make[/bold]  (inside the QNX environment)", highlight=False)


# --------------------------------------------------------------------------
# resmgr build | deploy | test | run  (the pipeline, spec §7)
# --------------------------------------------------------------------------


def _duration(ms: float | None) -> str:
    if ms is None:
        return ""
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.1f} s"


class PipelinePrinter:
    """Prints pipeline events as they happen."""

    def __init__(self, out: Console, verbose: bool = False, spec_path: Path | None = None) -> None:
        self.out = out
        self.verbose = verbose
        self.spec_path = spec_path
        self.build_lines: list[str] = []

    def __call__(self, event) -> None:  # event: resmgr_studio.pipeline.Event
        p = self.out.print
        stage = f"{event.stage:<9}"
        if event.status == "log":
            if event.stage == "build":
                self.build_lines.append(event.line or "")
                if self.verbose:
                    p(f"      [dim]{_escape(event.line)}[/dim]", highlight=False, soft_wrap=True)
            else:
                p(f"      {_escape(event.line)}", highlight=False, soft_wrap=True)
        elif event.status == "check":
            c = event.check or {}
            if c.get("status") == "pass":
                p(f"      [green]✓[/green] {c.get('check')}", highlight=False)
            elif c.get("status") == "skip":
                p(f"      [yellow]–[/yellow] {c.get('check')} [dim]skipped: {_escape(c.get('detail') or '')}[/dim]",
                  highlight=False, soft_wrap=True)
            else:
                p(f"      [red]✗[/red] [bold]{c.get('check')}[/bold]: expected {c.get('expected')!r}, "
                  f"got {c.get('actual')!r}", highlight=False, soft_wrap=True)
                if c.get("detail"):
                    p(f"          [dim]{_escape(c.get('detail'))}[/dim]", highlight=False, soft_wrap=True)
                if c.get("contract"):
                    spec = self.spec_path or "spec"
                    where = f"{spec}:{c['contract_line']}" if c.get("contract_line") else str(spec)
                    p(f"          [dim]contract: {c['contract']} ({_escape(where)})[/dim]",
                      highlight=False, soft_wrap=True)
        elif event.status == "passed":
            p(f"  [green]✓[/green] {stage} {_escape(event.message):<52} [dim]{_duration(event.duration_ms)}[/dim]",
              highlight=False, soft_wrap=True)
        elif event.status == "failed":
            if event.stage == "build" and self.build_lines and not self.verbose:
                for line in self.build_lines[-40:]:
                    p(f"      [dim]{_escape(line)}[/dim]", highlight=False, soft_wrap=True)
            p(f"  [red]✗[/red] {stage} {_escape(event.message)}", highlight=False, soft_wrap=True)
            if event.hint:
                p(f"              [yellow]{_escape(event.hint)}[/yellow]", highlight=False, soft_wrap=True)
        elif event.status == "skipped":
            p(f"  [dim]–[/dim] [dim]{stage} skipped[/dim]", highlight=False)


def _escape(text: object) -> str:
    from rich.markup import escape

    return escape(str(text or ""))


def _print_outcome(out: Console, result, verbose: bool) -> None:  # result: PipelineResult
    name = result.name or str(result.spec_path)
    if result.command == "check":
        name += " (your driver)"
    took = _duration(result.duration_ms)
    r = result.report
    target = result.target or {}
    where = f" on {target.get('system', 'QNX')} {target.get('release', '')}".rstrip() if target else ""
    out.print()
    if result.result == "pass":
        if r is not None:
            out.print(f"[bold green]PASS[/bold green] [bold]{name}[/bold]: {r.passed_count}/{len(r.checks)} checks "
                      f"passed{where} in {took}", highlight=False)
        else:
            out.print(f"[bold green]DONE[/bold green] [bold]{name}[/bold] in {took}", highlight=False)
    elif result.result == "fail":
        if r is not None and r.checks and r.failed_count + r.skipped_count == 0 and result.error:
            # Every check that ran passed, but the driver stopped answering (the watchdog fired).
            out.print(f"[bold red]FAIL[/bold red] [bold]{name}[/bold]: stopped answering after {r.passed_count} "
                      f"passing check{'' if r.passed_count == 1 else 's'}{where} ({took})", highlight=False)
        elif r is not None and r.checks:
            failed = r.failed_count + r.skipped_count
            out.print(f"[bold red]FAIL[/bold red] [bold]{name}[/bold]: {failed} of {len(r.checks)} checks did not "
                      f"pass{where} ({took})", highlight=False)
        else:
            out.print(f"[bold red]FAIL[/bold red] [bold]{name}[/bold]: the driver did not run correctly{where} "
                      f"({took})", highlight=False)
        if result.error:
            out.print(f"  {_escape(result.error)}", highlight=False, soft_wrap=True)
        if result.driver_exit and (not result.error or result.driver_exit not in result.error):
            out.print(f"  [red]The driver {_escape(result.driver_exit)} during the run.[/red]",
                      highlight=False, soft_wrap=True)
    else:
        out.print(f"[bold red]ERROR[/bold red] [bold]{name}[/bold]: stopped at [bold]{result.failed_stage}[/bold] "
                  f"({took})", highlight=False)

    summary = result.to_dict().get("coverage_summary")
    if summary:
        parts = [f"{summary['verified']} verified"]
        for key, words in (("failed", "broken"), ("skipped", "not reached"), ("not_verified", "not verifiable"),
                           ("off", "switched off")):
            if summary.get(key):
                parts.append(f"{summary[key]} {words}")
        total = sum(summary.values())
        out.print(f"  [dim]Contract: {total} promises — {', '.join(parts)}[/dim]", highlight=False)

    show_log = result.driver_log.strip() and (verbose or result.result != "pass")
    if show_log:
        out.print("[dim]Driver log:[/dim]")
        for line in result.driver_log.strip().splitlines()[-20:]:
            out.print(f"  [dim]{_escape(line)}[/dim]", highlight=False, soft_wrap=True)
    if result.report_path:
        out.print(f"[dim]Report: {result.report_path}[/dim]", highlight=False)


def _run_pipeline_command(command: str, spec_path: Path, output: Path, config: Optional[Path],
                          json_output: bool, verbose: bool, driver=None, junit: Optional[Path] = None) -> None:
    from resmgr_studio.pipeline import Pipeline

    listeners = []
    if not json_output:
        console.print(f"[bold]resmgr {command}[/bold] {spec_path}", highlight=False)
        listeners.append(PipelinePrinter(console, verbose, spec_path))
    result = Pipeline(spec_path, command, output_dir=output, target_config_path=config, listeners=listeners,
                      driver=driver, junit_path=junit).run()
    if json_output:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        _print_outcome(console, result, verbose)
        for note in result.notes:
            console.print(f"  [yellow]Note:[/yellow] {_escape(note)}", highlight=False, soft_wrap=True)
        if result.certificate_path:
            console.print(f"[dim]Certificate: {result.certificate_path}[/dim]", highlight=False)
        if junit is not None:
            console.print(f"[dim]JUnit: {junit}[/dim]", highlight=False)
    if result.exit_code != ExitCode.OK:
        raise typer.Exit(result.exit_code)


SpecArgument = Annotated[Path, typer.Argument(metavar="SPEC", help="The device spec, e.g. examples/thermo.yaml.")]
OutputOption = Annotated[Path, typer.Option("--output", "-o", help="Parent folder; the project goes in <output>/<name>/.")]
ConfigOption = Annotated[
    Optional[Path],
    typer.Option("--config", "-c", help="Target settings file (default: ./target.yaml, or $RESMGR_TARGET)."),
]
JsonOption = Annotated[bool, typer.Option("--json", help="Print the full result as JSON instead.")]
VerboseOption = Annotated[bool, typer.Option("--verbose", "-v", help="Show compiler output and the driver log.")]


@app.command()
def build(spec: SpecArgument, output: OutputOption = Path("build"), json_output: JsonOption = False,
          verbose: VerboseOption = False) -> None:
    """Generate the project and compile it with qcc."""
    _run_pipeline_command("build", spec, output, None, json_output, verbose)


@app.command()
def deploy(spec: SpecArgument, output: OutputOption = Path("build"), config: ConfigOption = None,
           json_output: JsonOption = False, verbose: VerboseOption = False) -> None:
    """Build, then copy the driver and test client to the QNX target."""
    _run_pipeline_command("deploy", spec, output, config, json_output, verbose)


@app.command("test")
def test_command(spec: SpecArgument, output: OutputOption = Path("build"), config: ConfigOption = None,
                 json_output: JsonOption = False, verbose: VerboseOption = False) -> None:
    """Start the built driver on the target, run every check, stop it, and report."""
    _run_pipeline_command("test", spec, output, config, json_output, verbose)


@app.command()
def run(spec: SpecArgument, output: OutputOption = Path("build"), config: ConfigOption = None,
        json_output: JsonOption = False, verbose: VerboseOption = False) -> None:
    """The whole pipeline: validate, generate, build, deploy, start, test, stop, report."""
    _run_pipeline_command("run", spec, output, config, json_output, verbose)


JunitOption = Annotated[Optional[Path], typer.Option("--junit", help="Also write the checks as JUnit XML, for CI.")]


@app.command()
def check(
    spec: SpecArgument,
    driver: Annotated[
        list[Path],
        typer.Option("--driver", "-d", help="Your driver: one or more .c files (repeat --driver), "
                                            "or one directory with a Makefile that builds $(OUT)."),
    ],
    cflags: Annotated[str, typer.Option("--cflags", help='Extra compiler flags, e.g. "-DBUG_RANGE".')] = "",
    args: Annotated[str, typer.Option("--args", help="Arguments to start the driver with.")] = "",
    output: OutputOption = Path("build"),
    config: ConfigOption = None,
    junit: JunitOption = None,
    json_output: JsonOption = False,
    verbose: VerboseOption = False,
) -> None:
    """Check a hand-written driver against the contract on QNX, with the same checks a generated one gets.

    The driver is built with qcc against the contract header (<name>_devctl.h), started on the target,
    checked, and stopped. The report and a conformance certificate go in <output>/<name>-check/.
    """
    from resmgr_studio.handwritten import DriverSource, DriverSourceError

    try:
        source = DriverSource(paths=list(driver), cflags=cflags, args=args)
    except DriverSourceError as err:
        err_console.print(f"[red]✗[/red] {_escape(str(err))}", highlight=False, soft_wrap=True)
        raise typer.Exit(ExitCode.BUILD_FAILED) from err
    _run_pipeline_command("check", spec, output, config, json_output, verbose, driver=source, junit=junit)


@app.command()
def contract(
    spec_path: SpecArgument,
    output: Annotated[
        Optional[Path], typer.Option("--output", "-o", help="Folder for the files (default: build/<name>-contract/).")
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Print machine-readable results.")] = False,
) -> None:
    """Write what you need to implement a contract by hand: the header and CONTRACT.md."""
    from resmgr_studio.generator import contract_files, write_project

    spec = _load_or_exit(spec_path)
    files = contract_files(spec)
    out_dir = output if output is not None else Path("build") / f"{spec.name}-contract"
    write_project(files, out_dir)
    if json_output:
        print(json.dumps({"name": spec.name, "output": str(out_dir), "files": sorted(files)}, indent=2))
        return
    console.print(f"[green]✓[/green] Contract for [bold]{spec.name}[/bold] → {out_dir}/", highlight=False)
    for rel in files:
        console.print(f"    {rel}", highlight=False)
    console.print(f"  Write your driver with [bold]#include \"{spec.name}_devctl.h\"[/bold], then check it:",
                  highlight=False)
    console.print(f"    resmgr check {spec_path} --driver my_driver.c", highlight=False)


# --------------------------------------------------------------------------
# resmgr serve
# --------------------------------------------------------------------------

DEFAULT_DASHBOARD = Path(__file__).resolve().parent.parent / "dashboard" / "dist"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


@app.command()
def serve(
    port: Annotated[int, typer.Option("--port", "-p", help="Port to listen on.")] = 8000,
    host: Annotated[str, typer.Option("--host", help="Address to listen on. Keep 127.0.0.1 unless you need remote access.")] = "127.0.0.1",
    output: OutputOption = Path("build"),
    config: ConfigOption = None,
    dashboard: Annotated[
        Optional[Path], typer.Option("--dashboard", help="Folder with the built dashboard (default: dashboard/dist).")
    ] = None,
) -> None:
    """Start the dashboard and its API."""
    import uvicorn

    from resmgr_studio.server.app import create_app

    static = dashboard or DEFAULT_DASHBOARD
    if host not in LOOPBACK:
        err_console.print(f"[yellow]![/yellow] Listening on {host}: anyone who can reach this machine can start runs "
                          "on your QNX target. There is no login.", highlight=False)
    web = create_app(output_dir=output, target_config_path=config, static_dir=static)
    shown = "localhost" if host in LOOPBACK else host
    console.print(f"[green]✓[/green] ResMgr Studio on [bold]http://{shown}:{port}[/bold]"
                  + ("" if (static / "index.html").is_file() else "  (API only: the dashboard is not built yet)"),
                  highlight=False)
    console.print(f"  API docs: http://{shown}:{port}/docs   ·   Ctrl+C to stop", highlight=False)
    uvicorn.run(web, host=host, port=port, log_level="warning")


# --------------------------------------------------------------------------
# resmgr target init | check
# --------------------------------------------------------------------------

target_app = typer.Typer(help="Set up and check the connection to the QNX target.", no_args_is_help=True)
app.add_typer(target_app, name="target")

TargetFileOption = Annotated[
    Optional[Path],
    typer.Option("--config", "-c", help="Target settings file (default: ./target.yaml, or $RESMGR_TARGET)."),
]


def _target_error_exit(message: str, hint: str = "", json_output: bool = False) -> None:
    if json_output:
        print(json.dumps({"ok": False, "error": message, "hint": hint}, indent=2))
    else:
        err_console.print(f"[red]✗[/red] {message}", highlight=False, soft_wrap=True)
        if hint:
            err_console.print(f"  {hint}", highlight=False, soft_wrap=True)
    raise typer.Exit(ExitCode.TARGET_ERROR)


@target_app.command("init")
def target_init(
    config: TargetFileOption = None,
    force: Annotated[bool, typer.Option("--force", "-f", help="Overwrite an existing file.")] = False,
) -> None:
    """Write a target.yaml with defaults for the VM from scripts/qnx-vm/."""
    from resmgr_studio.target import TargetConfig
    from resmgr_studio.target.config import config_path

    path = config_path(config)
    if path.exists() and not force:
        _target_error_exit(f"{path} already exists.", "Use --force to overwrite it.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TargetConfig().to_yaml(), encoding="utf-8")
    console.print(f"[green]✓[/green] Created [bold]{path}[/bold]", highlight=False)
    console.print("  Next: [bold]resmgr target check[/bold]")


@target_app.command("check")
def target_check(
    config: TargetFileOption = None,
    json_output: Annotated[bool, typer.Option("--json", help="Print machine-readable results.")] = False,
) -> None:
    """Connect to the target and confirm it is QNX 8.0 on x86_64."""
    from resmgr_studio.target import SshTransport, TargetConfigError, TargetError, TargetRunner, load_target_config

    try:
        cfg = load_target_config(config)
    except TargetConfigError as err:
        _target_error_exit(err.message, json_output=json_output)
        return
    runner = TargetRunner(cfg, SshTransport(cfg))
    try:
        info = runner.check()
    except TargetError as err:
        _target_error_exit(err.message, err.hint, json_output)
        return

    source = str(cfg.source) if cfg.source else "built-in defaults (no target.yaml)"
    if json_output:
        print(json.dumps({"ok": True, "target": cfg.address, "settings": source, **info.to_dict()}, indent=2))
        return
    console.print(
        f"[green]✓[/green] Connected to [bold]{info.hostname}[/bold] at {cfg.address}: "
        f"{info.system} {info.release} on {info.arch}, {info.rtt_ms:.0f} ms round trip",
        highlight=False, soft_wrap=True,
    )
    console.print(f"  Settings: {source}", highlight=False)
