"""Scheduled runs: every day or every weekday, at an hour (UTC), per project.

The worker calls ``start_due`` about once a minute. A slot is claimed with a
conditional update (``last_scheduled_at`` older than the slot), so with several
workers each slot starts exactly one run. A worker that was stopped for days
starts one run for the latest slot, not one per missed day. Turning a schedule
on does not start a run at once; the first one is at the next slot.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from sqlalchemy import or_, select, update

from proofline import audit, projects, tenancy
from proofline.orchestrator.runconfig import RunOptions
from proofline.storage.models import Organization, Project

if TYPE_CHECKING:
    from proofline.wiring import App

log = logging.getLogger(__name__)
Schedule = Literal["daily", "weekdays"]
SCHEDULES: tuple[str, ...] = ("daily", "weekdays")


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def latest_slot(schedule: str, hour: int, now: datetime) -> datetime | None:
    """The most recent moment the schedule asked for a run, at or before ``now``."""
    if schedule not in SCHEDULES:
        return None
    now = _aware(now)
    slot = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=1)
    while schedule == "weekdays" and slot.weekday() >= 5:
        slot -= timedelta(days=1)
    return slot


def next_slot(schedule: str, hour: int, now: datetime) -> datetime | None:
    latest = latest_slot(schedule, hour, now)
    if latest is None:
        return None
    slot = latest + timedelta(days=1)
    while schedule == "weekdays" and slot.weekday() >= 5:
        slot += timedelta(days=1)
    return slot


async def start_due(app: App, now: datetime | None = None) -> list[str]:
    """Start the runs whose slot has come. Returns the new run ids."""
    now = _aware(now or datetime.now(UTC))
    started: list[str] = []
    with tenancy.system():
        async with app.repo.session() as s:
            candidates = list(
                await s.scalars(select(Project).where(Project.schedule.in_(SCHEDULES)))
            )
        for project in candidates:
            slot = latest_slot(project.schedule or "", project.schedule_hour or 0, now)
            if slot is None or not projects.is_verified(project):
                continue
            async with app.repo.session() as s:
                claimed = await s.execute(
                    update(Project)
                    .where(
                        Project.id == project.id,
                        or_(Project.last_scheduled_at.is_(None), Project.last_scheduled_at < slot),
                    )
                    .values(last_scheduled_at=now)
                )
                org = await s.get(Organization, project.org_id)
            if claimed.rowcount != 1 or org is None:  # type: ignore[attr-defined]
                continue  # another worker took this slot, or nothing is due
            try:
                run = await projects.start_run(app.repo, app.settings, project, org, RunOptions())
            except Exception:  # one project must not stop the others
                log.exception("scheduled run for %s not started", project.id)
                continue
            await app.repo.record(run.id, "scheduled", slot=slot.isoformat())
            await audit.record(app.repo, org.id, "schedule", "run.started", f"run {run.id}",
                               project=project.slug, slot=slot.isoformat())  # fmt: skip
            started.append(run.id)
    return started
