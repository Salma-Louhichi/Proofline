"""How long run data is kept, and deleting an organization.

- Retention: an organization keeps finished runs for 30, 90, 180 or 365 days,
  or forever. The worker deletes older ones about once an hour: the run, its
  events, test files, failures, bug reports, approvals and artifacts on disk.
  Runs still waiting for a person are kept. The audit log is kept (it is the
  record of what happened), and each purge is written to it.
- Erasure: an owner deletes the organization and everything it holds.

Child rows are deleted explicitly, so this works the same on SQLite, which
does not enforce foreign keys here, and on PostgreSQL.
"""

from __future__ import annotations

import logging
import shutil
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import delete, func, select

from proofline import audit, tenancy, usage
from proofline.orchestrator.states import TERMINAL
from proofline.storage.models import (
    ApiKey,
    Approval,
    AuditEvent,
    BugReport,
    ErasedSpend,
    Failure,
    Invitation,
    Membership,
    Organization,
    Project,
    Run,
    RunEvent,
    StoryWork,
    TestFile,
    WebSession,
)

if TYPE_CHECKING:
    from pathlib import Path

    from proofline.storage.repo import Repository
    from proofline.wiring import App

log = logging.getLogger(__name__)
CHOICES = (30, 90, 180, 365)  # days; None keeps everything
_RUN_CHILDREN = (RunEvent, StoryWork, TestFile, Approval, BugReport, Failure)


async def _delete_runs(repo: Repository, run_ids: list[str], runs_dir: Path | None) -> None:
    if not run_ids:
        return
    async with repo.session() as s:
        for model in _RUN_CHILDREN:
            await s.execute(delete(model).where(model.run_id.in_(run_ids)))
        await s.execute(delete(Run).where(Run.id.in_(run_ids)))
    for run_id in run_ids if runs_dir else []:
        shutil.rmtree(runs_dir / run_id, ignore_errors=True)  # type: ignore[operator]


async def purge(app: App, now: datetime | None = None) -> int:
    """Delete finished runs older than each organization's retention. Returns how many."""
    now = now or datetime.now(UTC)
    total = 0
    with tenancy.system():
        async with app.repo.session() as s:
            orgs = list(
                await s.scalars(
                    select(Organization).where(Organization.retention_days.is_not(None))
                )
            )
        for org in orgs:
            cutoff = now - timedelta(days=int(org.retention_days or 0))
            async with app.repo.session() as s:
                rows = await s.execute(
                    select(Run.id, Run.state).where(Run.org_id == org.id, Run.created_at < cutoff)
                )
                old = [run_id for run_id, state in rows if state in TERMINAL]
            if not old:
                continue
            await _delete_runs(app.repo, old, app.settings.runs_dir)
            await audit.record(app.repo, org.id, "system", "data.purged",
                               f"{len(old)} runs", older_than_days=org.retention_days)  # fmt: skip
            total += len(old)
    return total


async def delete_organization(app: App, org_id: str) -> None:
    """Everything the organization holds. Its people's accounts stay: they may
    belong to other organizations."""
    with tenancy.system():
        async with app.repo.session() as s:
            run_ids = list(await s.scalars(select(Run.id).where(Run.org_id == org_id)))
            spent = await s.scalar(
                select(func.coalesce(func.sum(Run.cost_usd), 0.0)).where(
                    Run.org_id == org_id, Run.created_at >= usage.month_start(datetime.now(UTC))
                )
            )
            if spent:
                s.add(ErasedSpend(usd=float(spent)))
        await _delete_runs(app.repo, run_ids, app.settings.runs_dir)
        async with app.repo.session() as s:
            for model in (Project, ApiKey, Invitation, Membership):
                await s.execute(delete(model).where(model.org_id == org_id))
            await s.execute(delete(WebSession).where(WebSession.org_id == org_id))
            if app.repo.engine.dialect.name != "postgresql":
                # PostgreSQL removes the audit log through the organization's cascade
                # (the application role itself may not delete audit entries).
                await s.execute(delete(AuditEvent).where(AuditEvent.org_id == org_id))
            await s.execute(delete(Organization).where(Organization.id == org_id))
    log.info("organization %s deleted", org_id)


_last_purge: dict[str, datetime] = {}


async def purge_if_due(app: App, every: timedelta = timedelta(hours=1)) -> int:
    """Called by the worker every minute; purges at most once per ``every``."""
    now = datetime.now(UTC)
    last = _last_purge.get("at")
    if last is not None and now - last < every:
        return 0
    _last_purge["at"] = now
    return await purge(app, now)
