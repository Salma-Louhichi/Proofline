from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest

from fakes import PLAN, FakeSandbox, ScriptedLLM, author, make_engine_for, new_run, story_of
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.llm.client import Step
from proofline.llm.types import Message, ToolSpec
from proofline.orchestrator.runconfig import RunOptions, build_run_config
from proofline.orchestrator.states import RunState
from proofline.storage.repo import Repository, make_engine


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


@pytest.fixture
def registry(repo_root: Path) -> TargetRegistry:
    return TargetRegistry.load(repo_root / "targets.yaml")


async def test_full_run_through_every_state(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    llm = ScriptedLLM([PLAN, *[author] * 20])
    sandbox = FakeSandbox(failing={"test_tc001_x"})
    engine = make_engine_for(repo, registry, tmp_path, llm, sandbox)
    run_id = await new_run(repo, registry)

    run = await engine.drive(run_id)

    assert run.state == RunState.AWAITING_APPROVAL  # a bug report waits for a human
    transitions = [e.to_state for e in await repo.events(run_id) if e.kind == "transition"]
    assert transitions == [
        "indexing",
        "planning",
        "exploring",
        "authoring",
        "executing",
        "triaging",
        "reporting",
        "awaiting_approval",
    ]
    assert set(await repo.test_files(run_id)) == {
        "us04/test_us04.py",
        "us08/test_us08.py",
        "us09_ui/test_us09_ui.py",
    }
    # 1 plan + 3 exploring + 3 stories x 4 calls + 1 triage + 1 report
    assert run.cost_usd == pytest.approx(0.18)
    assert set(run.cost_by_agent) == {
        "planner",
        "explorer",
        "author",
        "author-ui",
        "triage",
        "reporter",
    }
    assert run.sitemap is not None
    assert run.sitemap["pages"][0]["route"] == "/cart"
    status = await repo.story_status(run_id)
    assert status["US-09:ui"].status == "done"
    [failure] = await repo.failures(run_id)
    assert failure.reruns == {"outcomes": ["failed", "failed", "failed"]}
    assert (failure.verdict, failure.status, failure.decided_by) == (
        "product_bug",
        "confirmed",
        "analyst",
    )
    [bug] = await repo.bug_reports(run_id)
    assert bug.title == "Discount is truncated instead of rounded"
    assert bug.criterion_id == "AC-08.3"
    assert "## Steps to reproduce" in bug.body
    assert "us08.test_us08::test_tc001_x" in bug.body
    assert run.report is not None
    assert "## Triage (1 failures)" in run.report
    assert (tmp_path / "runs" / run_id / "report.md").read_text() == run.report
    reruns = [r for r in sandbox.requests if r.select]
    assert len(reruns) == 3
    assert reruns[0].select == ["us08/test_us08.py::test_tc001_x"]


async def test_resume_after_crash_skips_finished_work(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    class SimulatedCrash(BaseException):
        """Like a SIGKILL: nothing in the engine catches it."""

    def crash_during_second_story(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        raise SimulatedCrash

    llm = ScriptedLLM([PLAN, *[author] * 3, *[author] * 4, crash_during_second_story])
    sandbox = FakeSandbox()
    run_id = await new_run(repo, registry)
    with pytest.raises((SimulatedCrash, BaseExceptionGroup)):
        await make_engine_for(repo, registry, tmp_path, llm, sandbox).drive(run_id)

    crashed = await repo.get_run(run_id)
    assert crashed.state == RunState.AUTHORING
    assert {s: w.status for s, w in (await repo.story_status(run_id)).items()} == {"US-08": "done"}
    spent_before = crashed.cost_usd

    # A new process resumes: no re-planning, US-08 is not re-authored.
    llm2 = ScriptedLLM([*[author] * 8])
    run = await make_engine_for(repo, registry, tmp_path, llm2, sandbox).drive(run_id)
    assert run.state == RunState.COMPLETED
    assert llm2.calls == 8  # US-04 and the US-09 UI story; no re-planning or re-exploring
    assert run.cost_usd == pytest.approx(spent_before + 0.08)
    assert len(await repo.test_files(run_id)) == 3


async def test_budget_cap_stops_the_run(repo: Repository, registry: TargetRegistry,
                                        tmp_path: Path) -> None:  # fmt: skip
    llm = ScriptedLLM([PLAN, *[author] * 15], cost=0.4)
    run_id = await new_run(repo, registry, max_usd=1.0)
    run = await make_engine_for(repo, registry, tmp_path, llm, FakeSandbox()).drive(run_id)
    assert run.state == RunState.STOPPED
    assert "dollar budget" in (run.stop_reason or "")
    assert run.cost_usd == pytest.approx(1.2)  # stops on the call that crosses the cap


async def test_cancel_request_is_honoured_between_steps(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    run_id = await new_run(repo, registry)
    await repo.request_cancel(run_id)
    run = await make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox()).drive(
        run_id
    )
    assert run.state == RunState.CANCELLED
    assert run.cost_usd == 0


async def test_unexpected_error_fails_the_run_with_a_reason(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    def broken(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        raise RuntimeError("model endpoint exploded")

    run_id = await new_run(repo, registry)
    run = await make_engine_for(
        repo, registry, tmp_path, ScriptedLLM([broken]), FakeSandbox()
    ).drive(run_id)
    assert run.state == RunState.FAILED
    assert run.stop_reason == "RuntimeError: model endpoint exploded"
    errors = [e for e in await repo.events(run_id) if e.kind == "error"]
    assert "model endpoint exploded" in errors[0].detail["traceback"]


async def test_story_with_invalid_answers_is_marked_failed_and_run_continues(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    def us04_breaks(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        return "not json" if story_of(messages) == "us04" else author(messages, tools)

    llm = ScriptedLLM([PLAN, *[us04_breaks] * 20])
    run_id = await new_run(repo, registry)
    run = await make_engine_for(repo, registry, tmp_path, llm, FakeSandbox()).drive(run_id)
    assert run.state == RunState.COMPLETED
    status = await repo.story_status(run_id)
    assert status["US-04"].status == "failed"
    assert "Authoring failed for: US-04" in (run.report or "")


def test_run_config_refuses_unpriced_models_and_targets_without_specs(
    registry: TargetRegistry,
) -> None:
    from proofline.guardrails import PolicyViolation
    from proofline.guardrails.targets import Target
    from proofline.llm.pricing import UnknownModelPriceError

    settings = Settings(_env_file=None)
    with pytest.raises(UnknownModelPriceError):
        build_run_config(registry.get("shoplite"), settings, RunOptions(model="mystery"))
    bare = Target(name="bare", owner="me", base_url="http://bare:1")
    with pytest.raises(PolicyViolation, match="no stories"):
        build_run_config(bare, settings, RunOptions(model="fake"))


async def test_explorer_only_gets_its_allowlisted_browser_tools(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    seen: list[set[str]] = []

    def record(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        seen.append({t.name for t in tools})
        return author(messages, tools)

    llm = ScriptedLLM([PLAN, *[record] * 15])
    run_id = await new_run(repo, registry)
    await make_engine_for(repo, registry, tmp_path, llm, FakeSandbox()).drive(run_id)
    assert seen[0] == {"browser_navigate", "browser_snapshot"}  # browser_evaluate filtered
    assert "write_test" in seen[3]


async def test_api_only_plan_skips_exploration(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    api_only = {"cases": [c for c in PLAN["cases"] if c["type"] == "api"]}
    llm = ScriptedLLM([api_only, *[author] * 8])
    run_id = await new_run(repo, registry)
    run = await make_engine_for(repo, registry, tmp_path, llm, FakeSandbox()).drive(run_id)
    assert run.state == RunState.COMPLETED
    assert run.sitemap is None
    assert llm.calls == 9


async def test_failed_exploration_falls_back_to_the_stories(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    def explorer_breaks(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        return (
            "no json"
            if "You are the Explorer" in (messages[0].content or "")
            else author(messages, tools)
        )

    llm = ScriptedLLM([PLAN, *[explorer_breaks] * 20])
    run_id = await new_run(repo, registry)
    run = await make_engine_for(repo, registry, tmp_path, llm, FakeSandbox()).drive(run_id)
    assert run.state == RunState.COMPLETED
    status = await repo.story_status(run_id)
    assert status["US-09:ui"].status == "done"  # written from the story, without a site map
    assert status["US-08"].status == "done"
    assert "exploration_failed" in [e.kind for e in await repo.events(run_id)]


def test_browser_container_is_locked_down() -> None:
    from proofline.guardrails.targets import Target
    from proofline.orchestrator.engine import browser_command

    target = Target(name="shoplite", owner="me", base_url="http://shoplite:8000")
    cmd = browser_command(image="pw@sha256:x", network="proofline-sandbox", target=target)
    joined = " ".join(cmd)
    for flag in ("--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
                 "--network proofline-sandbox", "--rm", "--isolated",
                 "--allowed-origins http://shoplite:8000"):  # fmt: skip
        assert flag in joined
    assert cmd.index("pw@sha256:x") > cmd.index("--network")


async def test_a_browser_that_cannot_start_does_not_fail_the_run(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    """As on Azure, where there is no Docker for the Explorer's browser."""
    from mcp import StdioServerParameters

    llm = ScriptedLLM([PLAN, *[author] * 20])
    engine = make_engine_for(repo, registry, tmp_path, llm, FakeSandbox())
    missing = StdioServerParameters(command=str(tmp_path / "no-docker-here"), args=[])
    engine.servers.browser = lambda **_: missing  # type: ignore[method-assign]
    run_id = await new_run(repo, registry)
    run = await engine.drive(run_id)
    assert run.state == RunState.COMPLETED
    events = {e.kind: e for e in await repo.events(run_id)}
    assert "exploration_failed" in events
    assert (await repo.story_status(run_id))["US-08"].status == "done"


def test_runs_on_a_backend_without_docker_skip_exploration(registry: TargetRegistry) -> None:
    shoplite = registry.get("shoplite")
    aca = Settings(_env_file=None, llm_model="fake", sandbox_backend="aca")
    docker = Settings(_env_file=None, llm_model="fake", sandbox_backend="docker")
    assert build_run_config(shoplite, aca, RunOptions())["explore"] is False
    assert build_run_config(shoplite, docker, RunOptions())["explore"] is True
    assert build_run_config(shoplite, docker, RunOptions(explore=False))["explore"] is False


async def test_a_run_that_never_reached_the_app_stops_with_a_clear_reason(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    """Every test timed out connecting: no reruns, no analysis, a plain message."""
    sandbox = FakeSandbox(unreachable=True)
    llm = ScriptedLLM([PLAN, *[author] * 20])
    run_id = await new_run(repo, registry)
    run = await make_engine_for(repo, registry, tmp_path, llm, sandbox).drive(run_id)
    assert run.state == RunState.FAILED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("No test could reach the application at http://shoplite")
    assert "ConnectTimeout" in run.stop_reason
    assert not [r for r in sandbox.requests if r.select]  # nothing was rerun


def test_a_connect_timeout_is_an_environment_problem() -> None:
    from proofline.triage.rules import from_message

    verdict = from_message("httpx.ConnectTimeout: timed out")
    assert verdict is not None
    assert verdict.kind == "environment"
    read = from_message("httpx.ReadTimeout: timed out")  # the app answered too slowly
    assert read is None or read.kind != "environment"


async def test_the_worker_decides_whether_there_is_a_browser_to_explore_with(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    """On Azure the web app wrote explore: true, and only the worker knows better."""
    run_id = await new_run(repo, registry)
    assert (await repo.get_run(run_id)).config["explore"] is True
    engine = make_engine_for(
        repo, registry, tmp_path, ScriptedLLM([PLAN, *[author] * 20]), FakeSandbox()
    )
    engine.settings = Settings(_env_file=None, sandbox_backend="aca")
    run = await engine.drive(run_id)
    assert run.sitemap is None
    assert "exploration_failed" not in [e.kind for e in await repo.events(run_id)]
    assert (await repo.story_status(run_id))["US-09:ui"].status == "done"


async def test_operations_named_in_the_test_data_are_always_shown_to_the_author(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    run = await repo.get_run(await new_run(repo, registry))
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox())
    query = "As a visitor, I want to create an account"
    without = await engine._relevant_operations(run, query, limit=2)
    assert "POST /api/test/reset" not in without
    shown = await engine._relevant_operations(
        run, query, limit=2, named_in="reset: POST /api/test/reset restores the seed data."
    )
    assert "POST /api/test/reset" in shown
    assert "204:" in shown  # so nobody has to guess what it answers
    assert "/api/orders/{order_id}" not in shown  # only what is named
