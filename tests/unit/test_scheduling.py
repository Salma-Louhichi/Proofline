"""Scheduled runs: the slot arithmetic, one run per slot whatever the number of
workers, no backlog after downtime, and the project page."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline import scheduling, tenancy
from proofline.storage.models import Project, Run
from proofline.wiring import App

MON_3AM = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)  # a Monday
SAT_3AM = datetime(2026, 12, 19, 3, 0, tzinfo=UTC)


def test_slots_follow_the_hour_and_skip_weekends() -> None:
    assert scheduling.latest_slot("daily", 2, MON_3AM) == datetime(2026, 12, 14, 2, tzinfo=UTC)
    assert scheduling.latest_slot("daily", 4, MON_3AM) == datetime(2026, 12, 13, 4, tzinfo=UTC)
    # Saturday 03:00: the latest weekday slot was Friday 02:00.
    assert scheduling.latest_slot("weekdays", 2, SAT_3AM) == datetime(2026, 12, 18, 2, tzinfo=UTC)
    assert scheduling.next_slot("weekdays", 2, SAT_3AM) == datetime(2026, 12, 21, 2, tzinfo=UTC)
    assert scheduling.next_slot("daily", 2, MON_3AM) == datetime(2026, 12, 15, 2, tzinfo=UTC)
    assert scheduling.latest_slot("off", 2, MON_3AM) is None


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        yield app


async def _runs(state: App) -> list[Run]:
    with tenancy.system():
        async with state.repo.session() as s:
            return list(await s.scalars(select(Run)))


async def _set(state: App, **fields: object) -> None:
    with tenancy.system():
        async with state.repo.session() as s:
            project = await s.scalar(select(Project).where(Project.slug == "shoplite-sample"))
        assert project is not None
        await state.accounts.update_project(project.org_id, project.id, **fields)


async def test_each_slot_starts_one_run_even_with_two_workers(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        page = await client.post("/settings/projects/shoplite-sample/schedule",
                                 data={"schedule": "daily", "hour": "2"}, headers=SAME)  # fmt: skip
        assert "now runs every day at 02:00 UTC" in page.text
        assert "Next run:" in page.text
    # Saving does not start a run now; the first is at the next slot.
    assert await scheduling.start_due(state) == []

    await _set(state, last_scheduled_at=datetime(2026, 12, 10, tzinfo=UTC))  # days of downtime
    first, second = await asyncio.gather(
        scheduling.start_due(state, MON_3AM), scheduling.start_due(state, MON_3AM)
    )
    assert len(first) + len(second) == 1  # one run, not one per worker or per missed day
    runs = await _runs(state)
    assert len(runs) == 1
    assert runs[0].project_id is not None
    assert "scheduled" in [e.kind for e in await state.repo.events(runs[0].id)]
    assert await scheduling.start_due(state, MON_3AM) == []  # this slot is done
    tomorrow = datetime(2026, 12, 15, 2, 30, tzinfo=UTC)
    assert len(await scheduling.start_due(state, tomorrow)) == 1


async def test_unverified_or_unscheduled_projects_never_start(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        await client.post("/settings/projects/shoplite-sample/schedule",
                          data={"schedule": "daily", "hour": "2"}, headers=SAME)  # fmt: skip
        await _set(state, last_scheduled_at=None, verified_at=None)
        assert await scheduling.start_due(state, MON_3AM) == []
        off = await client.post("/settings/projects/shoplite-sample/schedule",
                                data={"schedule": "off"}, headers=SAME)  # fmt: skip
        assert "Scheduled runs turned off" in off.text
        bad = await client.post("/settings/projects/shoplite-sample/schedule",
                                data={"schedule": "hourly"}, headers=SAME)  # fmt: skip
        assert bad.status_code == 422
    await _set(state, verified_at=datetime(2026, 12, 1, tzinfo=UTC))
    assert await scheduling.start_due(state, MON_3AM) == []  # off
    assert await _runs(state) == []


async def test_the_worker_schedules_once_a_minute_and_survives_failures(state: App) -> None:
    calls: list[int] = []

    async def scheduler() -> None:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("database hiccup")

    worker = state.worker(scheduler=scheduler, schedule_every_s=60)
    await worker._schedule()
    await worker._schedule()  # within the minute: not again
    assert calls == [1]
    worker.schedule_every_s = 0
    worker._next_schedule = 0
    await worker._schedule()  # raises inside, the worker carries on
    await worker._schedule()
    assert len(calls) == 3
