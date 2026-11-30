from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from fakes import PLAN, FakeSandbox, ScriptedLLM, author, make_engine_for, new_run
from proofline.guardrails.targets import TargetRegistry
from proofline.llm.budget import Budget
from proofline.llm.client import LLMClient
from proofline.llm.types import Completion, Message, ToolSpec
from proofline.orchestrator.states import RunState
from proofline.orchestrator.worker import Worker
from proofline.storage.repo import Repository, make_engine


class BlockingLLM:
    """Hangs on the first call until released, like a slow model."""

    model = "fake"

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    def __call__(self, budget: Budget, config: dict[str, Any]) -> LLMClient:
        return self

    async def complete(self, messages: Sequence[Message], *, tools: Sequence[ToolSpec] = (),
                       agent: str = "x", json_schema: Any = None) -> Completion:  # fmt: skip
        self.entered.set()
        await self.release.wait()
        raise AssertionError("never released in these tests")


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


@pytest.fixture
def registry(repo_root: Path) -> TargetRegistry:
    return TargetRegistry.load(repo_root / "targets.yaml")


class Reaper:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, run_id: str) -> int:
        self.calls.append(run_id)
        return 0


def worker(repo: Repository, engine: Any, reaper: Reaper, owner: str) -> Worker:
    return Worker(repo, engine, reaper=reaper, owner=owner, lease_s=0.3, poll_s=0.05)


async def test_cancel_stops_the_driving_task_and_reaps(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    llm, reaper = BlockingLLM(), Reaper()
    engine = make_engine_for(repo, registry, tmp_path, llm, FakeSandbox())  # type: ignore[arg-type]
    run_id = await new_run(repo, registry)
    w = worker(repo, engine, reaper, "w1")
    task = asyncio.create_task(w.run_once(run_id))
    await asyncio.wait_for(llm.entered.wait(), 5)
    await repo.request_cancel(run_id)
    await asyncio.wait_for(task, 5)
    run = await repo.get_run(run_id)
    assert run.state == RunState.CANCELLED
    assert reaper.calls == [run_id]
    assert run.lease_owner is None


async def test_shutdown_releases_the_run_and_another_worker_finishes_it(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    llm, reaper = BlockingLLM(), Reaper()
    engine = make_engine_for(repo, registry, tmp_path, llm, FakeSandbox())  # type: ignore[arg-type]
    run_id = await new_run(repo, registry)
    w1 = worker(repo, engine, reaper, "w1")
    task = asyncio.create_task(w1.run_forever())
    await asyncio.wait_for(llm.entered.wait(), 5)
    w1.stop()  # SIGTERM, e.g. `docker compose restart`
    await asyncio.wait_for(task, 5)

    paused = await repo.get_run(run_id)
    assert paused.state == RunState.PLANNING
    assert paused.lease_owner is None  # released at once, no need to wait for expiry
    assert reaper.calls == [run_id]

    engine2 = make_engine_for(repo, registry, tmp_path, ScriptedLLM([PLAN, *[author] * 15]),
                              FakeSandbox())  # fmt: skip
    finished_id = await worker(repo, engine2, Reaper(), "w2").run_once()
    assert finished_id == run_id
    run = await repo.get_run(run_id)
    assert run.state == RunState.COMPLETED
    assert run.attempts == 2
    kinds = [e.kind for e in await repo.events(run_id)]
    assert kinds.count("released") == 1
    assert "resumed" in kinds


async def test_lost_lease_hands_over_without_touching_state(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    llm, reaper = BlockingLLM(), Reaper()
    engine = make_engine_for(repo, registry, tmp_path, llm, FakeSandbox())  # type: ignore[arg-type]
    run_id = await new_run(repo, registry)
    task = asyncio.create_task(worker(repo, engine, reaper, "w1").run_once(run_id))
    await asyncio.wait_for(llm.entered.wait(), 5)
    await repo.update_run(run_id, lease_owner="someone-else")
    await asyncio.wait_for(task, 5)
    run = await repo.get_run(run_id)
    assert run.state == RunState.PLANNING
    assert run.lease_owner == "someone-else"


async def test_run_forever_picks_up_queued_runs(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM([PLAN, *[author] * 15]),
                             FakeSandbox())  # fmt: skip
    run_id = await new_run(repo, registry)
    w = worker(repo, engine, Reaper(), "w1")
    task = asyncio.create_task(w.run_forever())
    for _ in range(200):
        if (await repo.get_run(run_id)).state == RunState.COMPLETED:
            break
        await asyncio.sleep(0.05)
    w.stop()
    await asyncio.wait_for(task, 5)
    assert (await repo.get_run(run_id)).state == RunState.COMPLETED


async def test_run_once_with_nothing_to_do(repo: Repository, registry: TargetRegistry,
                                           tmp_path: Path) -> None:  # fmt: skip
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox())
    assert await worker(repo, engine, Reaper(), "w1").run_once() is None
