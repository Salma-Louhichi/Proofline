"""The audit log (QA 11): who did what, and when, in an organization.

Each entry names the person (their verified email), an API key, Stripe or the
system, the action, its target and a few details. It is append-only from the
application: there is no edit or delete path, and the database grants the
application role SELECT and INSERT only on the table (migration 0011). Exports
are CSV or JSON, for a date range.
"""

from __future__ import annotations

import csv
import io
import json
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from proofline import tenancy
from proofline.storage.models import AuditEvent

if TYPE_CHECKING:
    from datetime import datetime

    from proofline.storage.repo import Repository
    from proofline.web.auth import Viewer

COLUMNS = ("at", "actor", "action", "target", "detail")


def actor_of(person: Viewer | None) -> str:
    if person is None:
        return "system"
    return f"{person.name} <{person.user.email}>"


async def record(
    repo: Repository, org_id: str, actor: str, action: str, target: str = "", **detail: Any
) -> None:
    """Append one entry. Values are kept short; secrets never belong in ``detail``."""
    clean = {k: (v if isinstance(v, int | float | bool) or v is None else str(v)[:300])
             for k, v in detail.items()}  # fmt: skip
    with tenancy.acting_for(org_id):
        async with repo.session() as s:
            s.add(AuditEvent(org_id=org_id, actor=actor[:120], action=action[:48],
                             target=str(target)[:200], detail=clean))  # fmt: skip


async def entries(
    repo: Repository,
    org_id: str,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    action: str | None = None,
    limit: int = 10_000,
) -> list[AuditEvent]:
    query = select(AuditEvent).where(AuditEvent.org_id == org_id)
    if since is not None:
        query = query.where(AuditEvent.at >= since)
    if until is not None:
        query = query.where(AuditEvent.at < until)
    if action:
        query = query.where(AuditEvent.action.startswith(action))
    async with repo.session() as s:
        return list(await s.scalars(query.order_by(AuditEvent.at.desc(), AuditEvent.id.desc())
                                    .limit(limit)))  # fmt: skip


def _row(event: AuditEvent) -> dict[str, Any]:
    at = event.at.isoformat().replace("+00:00", "Z")
    return {"at": at, "actor": event.actor, "action": event.action, "target": event.target,
            "detail": event.detail}  # fmt: skip


def to_json(events: list[AuditEvent]) -> str:
    return json.dumps([_row(e) for e in events], indent=1, ensure_ascii=False)


def to_csv(events: list[AuditEvent]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    for event in events:
        row = _row(event)
        values = [row["at"], row["actor"], row["action"], row["target"],
                  json.dumps(row["detail"], ensure_ascii=False)]  # fmt: skip
        # Spreadsheets run cells that start with = + - @ as formulas: quote them.
        writer.writerow(["'" + v if v[:1] in "=+-@\t\r" else v for v in map(str, values)])
    return out.getvalue()
