from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from proofline.orchestrator.states import IllegalTransitionError, RunState
from proofline.storage.models import Run
from proofline.storage.repo import Repository, RunNotFoundError, make_engine


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


async def test_transitions_are_validated_and_logged(repo: Repository) -> None:
    run = await repo.create_run("shoplite", {"model": "fake"})
    assert run.state == RunState.QUEUED
    await repo.transition(run.id, RunState.INDEXING)
    with pytest.raises(IllegalTransitionError):
        await repo.transition(run.id, RunState.EXECUTING)
    done = await repo.transition(run.id, RunState.STOPPED, reason="dollar budget exhausted")
    assert done.finished_at is not None
    assert done.stop_reason == "dollar budget exhausted"
    stored = await repo.get_run(run.id)
    assert stored.started_at is not None
    assert stored.started_at.tzinfo is UTC
    kinds = [(e.kind, e.to_state) for e in await repo.events(run.id)]
    assert kinds == [("created", "queued"), ("transition", "indexing"), ("transition", "stopped")]


async def test_unknown_run(repo: Repository) -> None:
    with pytest.raises(RunNotFoundError):
        await repo.get_run("nope")
    with pytest.raises(RunNotFoundError):
        await repo.transition("nope", RunState.FAILED)


async def test_costs_accumulate(repo: Repository) -> None:
    run = await repo.create_run("shoplite", {})
    await repo.add_cost(run.id, "planner", 0.01)
    await repo.add_cost(run.id, "author", 0.02)
    await repo.add_cost(run.id, "author", 0.03)
    stored = await repo.get_run(run.id)
    assert stored.cost_usd == pytest.approx(0.06)
    assert stored.cost_by_agent == {"planner": 0.01, "author": pytest.approx(0.05)}
    assert stored.llm_calls == 3


async def test_lease_claim_renew_expire_and_release(repo: Repository) -> None:
    run = await repo.create_run("shoplite", {})
    claimed = await repo.claim("w1", lease_s=60)
    assert claimed is not None
    assert claimed.id == run.id
    assert claimed.lease_owner == "w1"
    assert await repo.claim("w2", lease_s=60) is None  # still leased
    assert await repo.renew(run.id, "w1", 60)
    assert not await repo.renew(run.id, "w2", 60)

    # The owner dies: its lease runs out and another worker resumes the run.
    expired = datetime.now(UTC) - timedelta(seconds=1)
    await repo.update_run(run.id, lease_expires_at=expired)
    resumed = await repo.claim("w2", lease_s=60)
    assert resumed is not None
    assert resumed.attempts == 2
    assert not await repo.renew(run.id, "w1", 60)

    await repo.release(run.id, "w2")
    again = await repo.claim("w3", lease_s=60, run_id=run.id)
    assert again is not None
    kinds = [e.kind for e in await repo.events(run.id)]
    assert kinds == ["created", "claimed", "resumed", "released", "resumed"]


async def test_terminal_runs_are_never_claimed(repo: Repository) -> None:
    run = await repo.create_run("shoplite", {})
    await repo.transition(run.id, RunState.CANCELLED, reason="x")
    assert await repo.claim("w1", 60) is None


async def test_concurrent_claims_have_one_winner(repo: Repository) -> None:
    await repo.create_run("shoplite", {})
    results = await asyncio.gather(*(repo.claim(f"w{i}", 60) for i in range(8)))
    winners = [r for r in results if isinstance(r, Run)]
    assert len(winners) == 1


async def test_cancel_request(repo: Repository) -> None:
    run = await repo.create_run("shoplite", {})
    await repo.transition(run.id, RunState.INDEXING)  # a worker is on it: it stops at a step
    asked = await repo.request_cancel(run.id)
    assert asked.cancel_requested
    assert asked.state == RunState.INDEXING
    await repo.request_cancel(run.id)  # idempotent
    assert [e.kind for e in await repo.events(run.id)].count("cancel_requested") == 1
    await repo.transition(run.id, RunState.CANCELLED, reason="cancel requested")
    finished = await repo.request_cancel(run.id)
    assert finished.state == RunState.CANCELLED


async def test_a_queued_run_is_cancelled_at_once(repo: Repository) -> None:
    run = await repo.create_run("shoplite", {})
    cancelled = await repo.request_cancel(run.id)  # no worker may ever come for it
    assert cancelled.state == RunState.CANCELLED
    assert cancelled.finished_at is not None
    assert await repo.claim("w1", 30) is None


async def test_story_files_are_replaced_atomically(repo: Repository) -> None:
    run = await repo.create_run("shoplite", {})
    await repo.save_story(run.id, "US-08", files={"us08/test_a.py": "a"}, case_ids={})
    await repo.save_story(run.id, "US-04", files={"us04/test_b.py": "b"}, case_ids={})
    await repo.save_story(run.id, "US-08", files={"us08/test_c.py": "c"},
                          case_ids={"us08/test_c.py": ["TC-001"]})  # fmt: skip
    assert await repo.test_files(run.id) == {"us04/test_b.py": "b", "us08/test_c.py": "c"}
    await repo.save_story(run.id, "US-01", files={}, case_ids={}, error="no valid answer")
    status = await repo.story_status(run.id)
    assert {s: w.status for s, w in status.items()} == {
        "US-01": "failed", "US-04": "done", "US-08": "done",
    }  # fmt: skip
    assert status["US-08"].case_ids == {"us08/test_c.py": ["TC-001"]}


async def test_naive_datetimes_are_refused(repo: Repository) -> None:
    run = await repo.create_run("shoplite", {})
    with pytest.raises(Exception, match="naive"):
        await repo.update_run(run.id, lease_expires_at=datetime(2026, 1, 1))
