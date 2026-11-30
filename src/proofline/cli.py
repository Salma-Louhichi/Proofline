"""Command-line interface: ``proofline --help``."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from proofline import __version__
from proofline.bench.bugs import BugCatalog, check_bug, check_clean, create_branches
from proofline.config import Settings
from proofline.guardrails import PolicyViolation
from proofline.guardrails.targets import TargetRegistry
from proofline.runner.models import Outcome
from proofline.runner.sandbox import SandboxLimits, SandboxRequest, run_in_sandbox

app = typer.Typer(help="Proofline: QA agents that prove what they find.", no_args_is_help=True)
sandbox_app = typer.Typer(help="Run test folders in the sandboxed runner.", no_args_is_help=True)
targets_app = typer.Typer(help="Inspect registered test targets.", no_args_is_help=True)
bench_app = typer.Typer(help="Benchmark: seeded bugs and their checks.", no_args_is_help=True)
app.add_typer(sandbox_app, name="sandbox")
app.add_typer(targets_app, name="targets")
app.add_typer(bench_app, name="bench")

console = Console()
BENCH_DIR = Path("benchmark")


@app.command()
def version() -> None:
    """Print the Proofline version."""
    console.print(__version__)


@targets_app.command("list")
def targets_list(
    targets_file: Annotated[Path | None, typer.Option(help="Defaults to targets.yaml.")] = None,
) -> None:
    """List registered targets and their write policy."""
    registry = TargetRegistry.load(targets_file or Settings().targets_file)
    table = Table("name", "base URL", "owner", "writes allowed")
    for t in registry.targets:
        table.add_row(t.name, t.url, t.owner, "yes" if t.test_env else "no (read-only)")
    console.print(table)


@sandbox_app.command("run")
def sandbox_run(
    tests_dir: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    target: Annotated[str, typer.Option("--target", "-t", help="Registered target name.")],
    timeout: Annotated[float | None, typer.Option(help="Seconds for the whole batch.")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Run TESTS_DIR against TARGET inside a throwaway, network-restricted container."""
    settings = Settings()
    try:
        registered = TargetRegistry.load(settings.targets_file).get(target)
    except PolicyViolation as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc
    run_id = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    request = SandboxRequest(
        tests_dir=tests_dir,
        artifacts_dir=settings.runs_dir / run_id / "artifacts",
        target=registered,
        image=settings.runner_image,
        network=settings.sandbox_network,
        limits=SandboxLimits(timeout_s=timeout or settings.sandbox_timeout_s),
        run_id=run_id,
    )
    result = asyncio.run(run_in_sandbox(request, docker=settings.docker_binary))
    (request.artifacts_dir.parent / "result.json").write_text(result.model_dump_json(indent=2))

    if json_output:
        typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
    else:
        table = Table("test", "outcome", "seconds", "message", title=f"Run {run_id}")
        colours = {Outcome.PASSED: "green", Outcome.SKIPPED: "yellow"}
        for case in result.cases:
            colour = colours.get(case.outcome, "red")
            table.add_row(
                case.node_id,
                f"[{colour}]{case.outcome}[/{colour}]",
                f"{case.duration_s:.2f}",
                (case.message or "")[:80],
            )
        console.print(table)
        s = result.summary
        console.print(
            f"{s.passed} passed, {s.failed} failed, {s.errors} errors, {s.skipped} skipped "
            f"in {s.duration_s:.1f}s · network violations: {result.network_violations}"
            + (" · [red]TIMED OUT[/red]" if result.timed_out else "")
        )
        console.print(f"Artifacts: {request.artifacts_dir}")
    raise typer.Exit(0 if result.ok else 1)


def _catalog(bench_dir: Path) -> BugCatalog:
    return BugCatalog.load(bench_dir / "bugs.yaml")


@bench_app.command("bugs")
def bench_bugs(bench_dir: Annotated[Path, typer.Option()] = BENCH_DIR) -> None:
    """List the seeded bugs."""
    table = Table("id", "story", "type", "title", "branch")
    for bug in _catalog(bench_dir).bugs:
        table.add_row(bug.id, bug.story, bug.type, bug.title, bug.branch)
    console.print(table)


@bench_app.command("check")
def bench_check(
    bench_dir: Annotated[Path, typer.Option()] = BENCH_DIR,
    only: Annotated[list[str] | None, typer.Option(help="Bug ids to check.")] = None,
) -> None:
    """Prove each seeded bug is real: oracles pass on clean code and fail with the patch."""
    catalog = _catalog(bench_dir)
    app_dir, patches = bench_dir / catalog.app, bench_dir / "bugs"
    clean = check_clean(app_dir, catalog)
    if clean.returncode != 0:
        console.print("[red]Oracle tests fail on the clean app:[/red]\n" + clean.stdout[-3000:])
        raise typer.Exit(1)
    console.print("[green]clean app: all oracle tests pass[/green]")
    failures = 0
    for bug in catalog.bugs:
        if only and bug.id not in only:
            continue
        result = check_bug(bug, app_dir, patches)
        if result.ok:
            console.print(f"[green]✓[/green] {bug.id} {bug.title}")
        else:
            failures += 1
            reason = "patch does not apply" if not result.applied else "oracles still pass"
            console.print(f"[red]✗ {bug.id} {bug.title}: {reason}[/red]\n{result.output}")
    raise typer.Exit(1 if failures else 0)


@bench_app.command("branches")
def bench_branches(
    bench_dir: Annotated[Path, typer.Option()] = BENCH_DIR,
    base: Annotated[str, typer.Option(help="Branch the bugs are applied to.")] = "main",
) -> None:
    """Create or refresh one bug/<id>-<slug> branch per seeded bug."""
    catalog = _catalog(bench_dir)
    create_branches(catalog, Path.cwd(), bench_dir / "bugs", base=base)
    for bug in catalog.bugs:
        console.print(f"{bug.branch}")
