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


async def test_full_run_through_every_state(repo: Repository, registry: TargetRegistry,
                                            tmp_path: Path) -> None:  # fmt: skip
    llm = ScriptedLLM([PLAN, *[author] * 8])
    sandbox = FakeSandbox(failing={"test_tc001_x"})
    engine = make_engine_for(repo, registry, tmp_path, llm, sandbox)
    run_id = await new_run(repo, registry)

    run = await engine.drive(run_id)

    assert run.state == RunState.COMPLETED
    transitions = [e.to_state for e in await repo.events(run_id) if e.kind == "transition"]
    assert transitions == ["planning", "authoring", "executing", "reporting", "completed"]
    assert set(await repo.test_files(run_id)) == {"us04/test_us04.py", "us08/test_us08.py"}
    assert run.cost_usd == pytest.approx(0.09)  # 1 plan + 2 stories x 4 calls
    assert set(run.cost_by_agent) == {"planner", "author"}
    assert run.execution is not None
    assert run.execution["summary"]["failed"] == 1
    assert run.report is not None
    assert "us08.test_us08::test_tc001_x** (AC-08.3 · rounding)" in run.report
    assert (tmp_path / "runs" / run_id / "report.md").read_text() == run.report
    executed = [r for r in sandbox.requests if not r.pytest_args]
    assert executed[0].tests_dir == tmp_path / "runs" / run_id / "suite"


async def test_resume_after_crash_skips_finished_work(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    class SimulatedCrash(BaseException):
        """Like a SIGKILL: nothing in the engine catches it."""

    def crash_during_second_story(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        raise SimulatedCrash

    llm = ScriptedLLM([PLAN, *[author] * 4, crash_during_second_story])
    sandbox = FakeSandbox()
    run_id = await new_run(repo, registry)
    with pytest.raises((SimulatedCrash, BaseExceptionGroup)):
        await make_engine_for(repo, registry, tmp_path, llm, sandbox).drive(run_id)

    crashed = await repo.get_run(run_id)
    assert crashed.state == RunState.AUTHORING
    assert {s: w.status for s, w in (await repo.story_status(run_id)).items()} == {"US-08": "done"}
    spent_before = crashed.cost_usd

    # A new process resumes: no re-planning, US-08 is not re-authored.
    llm2 = ScriptedLLM([*[author] * 4])
    run = await make_engine_for(repo, registry, tmp_path, llm2, sandbox).drive(run_id)
    assert run.state == RunState.COMPLETED
    assert llm2.calls == 4
    assert run.cost_usd == pytest.approx(spent_before + 0.04)
    assert set(await repo.test_files(run_id)) == {"us04/test_us04.py", "us08/test_us08.py"}


async def test_budget_cap_stops_the_run(repo: Repository, registry: TargetRegistry,
                                        tmp_path: Path) -> None:  # fmt: skip
    llm = ScriptedLLM([PLAN, *[author] * 8], cost=0.4)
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

    llm = ScriptedLLM([PLAN, *[us04_breaks] * 7])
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
