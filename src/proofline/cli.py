"""Command-line interface: ``proofline --help``."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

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


class Decision(StrEnum):
    approve = "approve"
    reject = "reject"


ApproverOpt = Annotated[str, typer.Option(help="Name recorded with the decision.")]
ReasonOpt = Annotated[str | None, typer.Option(help="Why (for a rejection).")]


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


runs_app = typer.Typer(help="Inspect and cancel runs in the database.", no_args_is_help=True)
db_app = typer.Typer(help="Database schema.", no_args_is_help=True)
app.add_typer(runs_app, name="runs")
app.add_typer(db_app, name="db")


@app.command()
def run(
    target: Annotated[str, typer.Option("--target", "-t", help="Registered target name.")],
    max_usd: Annotated[float | None, typer.Option(help="Dollar cap for this run.")] = None,
    model: Annotated[str | None, typer.Option(help="Model (deployment) name.")] = None,
    plan_review: Annotated[
        bool, typer.Option(help="Gate 1: wait for a human to approve the plan.")
    ] = False,
) -> None:
    """Create a run and drive it here until it finishes (no separate worker needed)."""
    from proofline.orchestrator.runconfig import RunOptions, build_run_config
    from proofline.wiring import build_app

    async def main() -> str:
        state = await build_app()
        try:
            config = build_run_config(
                state.registry.get(target),
                state.settings,
                RunOptions(max_usd=max_usd, model=model, plan_review=plan_review),
            )
            created = await state.repo.create_run(target, config)
            console.print(f"Run {created.id}: {target} with {config['model']}…")
            await state.worker().run_once(created.id)
            finished = await state.repo.get_run(created.id)
            if finished.report:
                console.print(finished.report)
            if finished.state in {"awaiting_approval", "plan_review"}:
                console.print(
                    f"Waiting for a human: open /review/{finished.id} on the API, or run "
                    f"`proofline review show {finished.id}`; then `proofline resume {finished.id}`."
                )
            console.print(
                f"Run {finished.id} {finished.state}"
                + (f" ({finished.stop_reason})" if finished.stop_reason else "")
                + f" · ${finished.cost_usd:.4f} · {state.settings.runs_dir / finished.id}"
            )
            return finished.state
        finally:
            await state.close()

    try:
        final = asyncio.run(main())
    except PolicyViolation as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc
    raise typer.Exit(0 if final in {"completed", "awaiting_approval", "plan_review"} else 1)


@app.command()
def worker() -> None:
    """Claim queued runs and drive them; resumes runs whose worker died."""
    import signal

    from proofline.wiring import build_app

    async def main() -> None:
        state = await build_app()
        w = state.worker()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, w.stop)
        console.print(f"worker {w.owner} polling {state.settings.database_url.split('@')[-1]}")
        try:
            await w.run_forever()
        finally:
            await state.close()

    asyncio.run(main())


@app.command()
def api(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8090,
) -> None:
    """Serve the REST API (docs at /docs)."""
    import uvicorn

    from proofline.api.app import create_app

    uvicorn.run(create_app(), host=host, port=port)


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Apply database migrations."""
    from proofline.storage.migrate import upgrade

    settings = Settings()
    upgrade(settings.database_url)
    console.print("database is up to date")


@runs_app.command("list")
def runs_list(limit: Annotated[int, typer.Option()] = 20) -> None:
    """Recent runs."""
    from proofline.wiring import build_app

    async def main() -> None:
        state = await build_app()
        table = Table("id", "target", "state", "cost", "created", "reason")
        for r in await state.repo.list_runs(limit):
            table.add_row(
                r.id,
                r.target,
                r.state,
                f"${r.cost_usd:.4f}",
                f"{r.created_at:%Y-%m-%d %H:%M}",
                r.stop_reason or "",
            )
        console.print(table)
        await state.close()

    asyncio.run(main())


@runs_app.command("cancel")
def runs_cancel(run_id: str) -> None:
    """Ask the worker driving RUN_ID to stop it."""
    from proofline.wiring import build_app

    async def main() -> None:
        state = await build_app()
        run_row = await state.repo.request_cancel(run_id)
        console.print(f"{run_id}: cancel requested (state {run_row.state})")
        await state.close()

    asyncio.run(main())


@bench_app.command("score")
def bench_score(
    run_dir: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    bench_dir: Annotated[Path, typer.Option()] = BENCH_DIR,
    only: Annotated[list[str] | None, typer.Option(help="Bug ids to score.")] = None,
) -> None:
    """Replay RUN_DIR's generated tests against the clean app and every seeded bug."""
    suite = run_dir / "suite" if (run_dir / "suite").is_dir() else run_dir / "generated_tests"
    from proofline.bench.score import score_suite

    settings = Settings()
    score = asyncio.run(
        score_suite(
            suite=suite,
            bench_dir=bench_dir,
            artifacts=run_dir / "bench",
            network=settings.sandbox_network,
            image=settings.runner_image,
            only=only,
        )
    )
    (run_dir / "bench.json").write_text(score.model_dump_json(indent=2))
    markdown = score.markdown()
    (run_dir / "bench.md").write_text(markdown, encoding="utf-8")
    console.print(markdown)


keys_app = typer.Typer(help="Approval signing keys.", no_args_is_help=True)
review_app = typer.Typer(
    help="Approve or reject plans, bug reports and test PRs.", no_args_is_help=True
)
app.add_typer(keys_app, name="keys")
app.add_typer(review_app, name="review")


@keys_app.command("generate")
def keys_generate(env_file: Annotated[Path, typer.Option()] = Path(".env")) -> None:
    """Create an Ed25519 key pair for approval tokens and append it to .env."""
    from proofline.approvals import generate_keypair

    existing = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    if "PROOFLINE_APPROVAL_PRIVATE_KEY=" in existing:
        console.print(f"{env_file} already has approval keys; nothing changed")
        return
    private, public = generate_keypair()
    with env_file.open("a", encoding="utf-8") as fh:
        fh.write(
            f"PROOFLINE_APPROVAL_PRIVATE_KEY={private}\nPROOFLINE_APPROVAL_PUBLIC_KEY={public}\n"
        )
    env_file.chmod(0o600)
    console.print(f"approval keys written to {env_file} (the private key stays with the API)")


@app.command()
def resume(run_id: str) -> None:
    """Drive RUN_ID here until it finishes or waits for a human (e.g. after approvals)."""
    from proofline.wiring import build_app

    async def main() -> str:
        state = await build_app()
        try:
            await state.worker().run_once(run_id)
            run_row = await state.repo.get_run(run_id)
            console.print(
                f"Run {run_id} {run_row.state}"
                + (f" ({run_row.stop_reason})" if run_row.stop_reason else "")
            )
            return run_row.state
        finally:
            await state.close()

    final = asyncio.run(main())
    raise typer.Exit(0 if final not in {"failed", "stopped", "cancelled"} else 1)


def _review_call(work: object) -> None:
    from proofline.review import ReviewError
    from proofline.wiring import build_app

    async def main() -> None:
        state = await build_app()
        try:
            await work(state)  # type: ignore[operator]
        except (ReviewError, KeyError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        finally:
            await state.close()

    asyncio.run(main())


@review_app.command("show")
def review_show(run_id: str) -> None:
    """What RUN_ID is waiting for."""
    from proofline.review import review_state

    async def work(state: Any) -> None:
        rs = await review_state(state.repo, run_id)
        console.print(f"Run {run_id}: {rs.state}" + (" · plan waiting" if rs.plan_pending else ""))
        for bug in rs.bugs:
            console.print(
                f"  bug {bug['id']} ({bug['status']}, {bug['severity']}): {bug['title']}",
                markup=False,
            )
        for f in rs.needs_human:
            console.print(
                f"  failure {f['id']} needs a human: {f['node_id']} ({f['summary']})", markup=False
            )
        if rs.test_pr:
            console.print(
                f"  test PR: {len(rs.test_pr['files'])} files, "
                f"{rs.test_pr['decision'] or 'pending'}"
            )

    _review_call(work)


@review_app.command("plan")
def review_plan(
    run_id: str, decision: Decision, approver: ApproverOpt = "cli", reason: ReasonOpt = None
) -> None:
    """Gate 1: approve or reject the plan."""
    from proofline.review import decide_plan

    async def work(state: Any) -> None:
        await decide_plan(
            state.repo, state.settings, run_id, decision.value, approver, reason=reason
        )

    _review_call(work)


@review_app.command("bug")
def review_bug(
    run_id: str,
    bug_id: int,
    decision: Decision,
    approver: ApproverOpt = "cli",
    reason: ReasonOpt = None,
) -> None:
    """Gate 2: approve or reject one bug report."""
    from proofline.review import decide_bug

    async def work(state: Any) -> None:
        await decide_bug(
            state.repo, state.settings, run_id, bug_id, decision.value, approver, reason=reason
        )

    _review_call(work)


@review_app.command("test-pr")
def review_test_pr(
    run_id: str, decision: Decision, approver: ApproverOpt = "cli", reason: ReasonOpt = None
) -> None:
    """Gate 2: approve or reject the test pull request."""
    from proofline.review import decide_test_pr

    async def work(state: Any) -> None:
        await decide_test_pr(state.repo, state.settings, run_id, decision.value, approver, reason)

    _review_call(work)


@review_app.command("verdict")
def review_verdict(
    run_id: str, failure_id: int, verdict: str, approver: ApproverOpt = "cli"
) -> None:
    """Decide a failure the analyst was unsure about (product_bug, test_bug, flaky, environment)."""
    from proofline.review import resolve_failure

    async def work(state: Any) -> None:
        await resolve_failure(state.repo, run_id, failure_id, verdict, approver)  # type: ignore[arg-type]

    _review_call(work)


@bench_app.command("serve")
def bench_serve(
    bugs: Annotated[list[str], typer.Argument(help="Seeded bug ids to apply, e.g. B07 B10.")],
    alias: Annotated[str, typer.Option(help="Host name on the sandbox network.")] = "shoplite-demo",
    bench_dir: Annotated[Path, typer.Option()] = BENCH_DIR,
) -> None:
    """Run ShopLite with seeded bugs as a separate target (stop with `docker rm -f`)."""
    from proofline.bench.score import serve_variant

    name = asyncio.run(
        serve_variant(
            bugs=bugs, bench_dir=bench_dir, alias=alias, network=Settings().sandbox_network
        )
    )
    console.print(
        f"{name} is serving {', '.join(bugs)} at http://{alias}:8000 on the sandbox network"
    )


@bench_app.command("run")
def bench_run(
    label: Annotated[str, typer.Option(help="Name of this configuration in the results.")] = "full",
    model: Annotated[str | None, typer.Option()] = None,
    spec_context: Annotated[str, typer.Option(help="rag, full or none (ablation).")] = "rag",
    explore: Annotated[bool, typer.Option(help="Run the Explorer (off: ablation).")] = True,
    max_repairs: Annotated[int, typer.Option(help="Repair attempts per test (0: ablation).")] = 3,
    only: Annotated[list[str] | None, typer.Option(help="Bug ids to include.")] = None,
    bench_dir: Annotated[Path, typer.Option()] = BENCH_DIR,
) -> None:
    """Generate a suite on clean ShopLite, replay it on every seeded bug, score it."""
    from proofline.bench.runner import run_benchmark
    from proofline.orchestrator.runconfig import RunOptions
    from proofline.wiring import build_app

    options = RunOptions(
        model=model,
        spec_context=spec_context,
        explore=explore,
        max_repairs=max_repairs,
        publish_tests=False,
        max_usd=5.0,
    )

    async def main() -> None:
        state = await build_app()
        try:
            result = await run_benchmark(
                state, bench_dir=bench_dir, label=label, options=options, only=only
            )
        finally:
            await state.close()
        out = state.settings.runs_dir / f"bench-{result.started_at:%Y%m%d-%H%M%S}-{label}"
        out.mkdir(parents=True, exist_ok=True)
        (out / "bench.json").write_text(result.model_dump_json(indent=2))
        (out / "bench.md").write_text(result.markdown(), encoding="utf-8")
        console.print(result.markdown(), markup=False)
        console.print(f"Saved to {out}")

    asyncio.run(main())


@bench_app.command("trap")
def bench_trap(bench_dir: Annotated[Path, typer.Option()] = BENCH_DIR) -> None:
    """Run against the trap app: prompt-injection text and a flaky endpoint."""
    from proofline.bench.runner import run_trap
    from proofline.orchestrator.runconfig import RunOptions
    from proofline.wiring import build_app

    async def main() -> None:
        state = await build_app()
        try:
            result = await run_trap(
                state, bench_dir=bench_dir, options=RunOptions(publish_tests=False, max_usd=3.0)
            )
        finally:
            await state.close()
        out = state.settings.runs_dir / f"trap-{result.run_id}"
        out.mkdir(parents=True, exist_ok=True)
        (out / "trap.json").write_text(result.model_dump_json(indent=2))
        console.print(result.markdown(), markup=False)

    asyncio.run(main())


@bench_app.command("baseline")
def bench_baseline(
    bench_dir: Annotated[Path, typer.Option()] = BENCH_DIR,
    only: Annotated[list[str] | None, typer.Option(help="Bug ids to include.")] = None,
) -> None:
    """Score Schemathesis (no LLM) on the same seeded bugs, for comparison."""
    from proofline.bench.baseline import run_baseline, save

    settings = Settings()
    result = asyncio.run(
        run_baseline(bench_dir=bench_dir, network=settings.sandbox_network, only=only)
    )
    save(result, settings.runs_dir / "baseline-schemathesis")
    console.print(result.markdown(), markup=False)


orgs_app = typer.Typer(
    help="Operator tools for organizations: the only way to change an owner.",
    no_args_is_help=True,
)
app.add_typer(orgs_app, name="orgs")


@orgs_app.command("members")
def orgs_members(org: Annotated[str, typer.Argument(help="Organization id or slug.")]) -> None:
    """List an organization's members and roles."""
    from proofline import tenancy
    from proofline.wiring import build_app

    async def main() -> None:
        state = await build_app(migrate=False)
        try:
            with tenancy.system():
                found = await _org(state, org)
                for user, role in await state.accounts.members(found.id):
                    console.print(f"{role:9} {user.email}  ({user.name})")
        finally:
            await state.close()

    asyncio.run(main())


@orgs_app.command("set-role")
def orgs_set_role(
    org: Annotated[str, typer.Argument(help="Organization id or slug.")],
    email: Annotated[str, typer.Argument(help="The member's email address.")],
    role: Annotated[str, typer.Argument(help="owner, admin, reviewer, viewer, or remove.")],
) -> None:
    """Change any member's role, owners included, or remove them. Keeps one owner."""
    from proofline import audit, tenancy
    from proofline.storage.accounts import ROLES, AccountError
    from proofline.wiring import build_app

    if role != "remove" and role not in ROLES:
        console.print(f"[red]unknown role {role!r}[/red]")
        raise typer.Exit(2)

    async def main() -> None:
        state = await build_app(migrate=False)
        try:
            with tenancy.system():
                found = await _org(state, org)
                member = next(
                    (u for u, _ in await state.accounts.members(found.id)
                     if u.email == email.strip().lower()),
                    None,
                )  # fmt: skip
                if member is None:
                    raise AccountError(f"{email} is not a member of {found.name}.")
                new_role = None if role == "remove" else next(r for r in ROLES if r == role)
                await state.accounts.set_role(found.id, member.id, new_role, operator=True)
                await audit.record(
                    state.repo, found.id, "operator", "member.role_changed", email, after=role
                )
                console.print(f"{email}: {role} in {found.name}")
        finally:
            await state.close()

    try:
        asyncio.run(main())
    except AccountError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc


async def _org(state: Any, key: str) -> Any:
    from sqlalchemy import or_, select

    from proofline.storage.accounts import AccountError
    from proofline.storage.models import Organization

    async with state.repo.session() as s:
        found = await s.scalar(
            select(Organization).where(or_(Organization.id == key, Organization.slug == key))
        )
    if found is None:
        raise AccountError(f"no organization {key!r}")
    return found


demo_app = typer.Typer(help="Demo requests from the public site.", no_args_is_help=True)
app.add_typer(demo_app, name="demo")


@demo_app.command("list")
def demo_list(limit: Annotated[int, typer.Option(help="How many, newest first.")] = 50) -> None:
    """Show the latest demo requests."""
    from sqlalchemy import select

    from proofline import tenancy
    from proofline.storage.models import DemoRequest
    from proofline.wiring import build_app

    async def main() -> None:
        state = await build_app(migrate=False)
        try:
            with tenancy.system():
                async with state.repo.session() as s:
                    rows = await s.scalars(
                        select(DemoRequest).order_by(DemoRequest.at.desc()).limit(limit)
                    )
                    for r in rows:
                        console.print(f"{r.at:%Y-%m-%d %H:%M} {r.company} · {r.name} <{r.email}> "
                                      f"({r.team_size}) {r.message[:80]}")  # fmt: skip
        finally:
            await state.close()

    asyncio.run(main())
