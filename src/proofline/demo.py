"""Demo requests from the public site: stored, rate limited, and sent to the
operator's inbox when a mail server is configured (PROOFLINE_DEMO_NOTIFY_EMAIL)."""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING

from sqlalchemy import select

from proofline import mailer, tenancy
from proofline.storage.models import DemoRequest

if TYPE_CHECKING:
    from proofline.wiring import App

log = logging.getLogger(__name__)
PER_HOUR = 5
_seen: dict[str, deque[float]] = defaultdict(deque)


def allow(client: str, now: float | None = None) -> bool:
    """At most PER_HOUR requests per address per hour (per process: enough for a form)."""
    now = now or time.monotonic()
    hits = _seen[client]
    while hits and now - hits[0] > 3600:
        hits.popleft()
    if len(hits) >= PER_HOUR:
        return False
    hits.append(now)
    return True


async def latest(app: App, limit: int = 200) -> list[DemoRequest]:
    with tenancy.system():
        async with app.repo.session() as s:
            rows = select(DemoRequest).order_by(DemoRequest.at.desc()).limit(limit)
            return list(await s.scalars(rows))


async def save(app: App, value: dict[str, str]) -> None:
    fields = {k: (value.get(k) or "").strip() for k in ("name", "email", "company",
                                                        "team_size", "message")}  # fmt: skip
    with tenancy.system():
        async with app.repo.session() as s:
            s.add(DemoRequest(**fields))
    target = app.settings.demo_notify_email
    if target and mailer.configured(app.settings):
        body = "\n".join(f"{k}: {v}" for k, v in fields.items())
        try:
            await mailer.send_text(app.settings, target, f"Demo request: {fields['company']}",
                                   body)  # fmt: skip
        except mailer.MailError:
            log.exception("demo request saved, but the notification email failed")
