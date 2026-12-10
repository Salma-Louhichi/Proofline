"""Plans and monthly usage limits per organization (QA 10).

A plan includes a number of runs and a model budget per calendar month (UTC).
An owner may set a lower spending cap. Every run starts through ``check``:
over the quota or the cap, the run is refused with a plain reason, and a run
that starts gets at most what is left of the month's budget as its own cap.
The operator's default organization has no limits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from proofline import tenancy
from proofline.guardrails import PolicyViolation
from proofline.storage.models import ErasedSpend, Run

if TYPE_CHECKING:
    from proofline.storage.models import Organization
    from proofline.storage.repo import Repository


@dataclass(frozen=True)
class Plan:
    key: str
    name: str
    price_usd: int  # per month
    runs: int  # included per month
    model_usd: float  # model budget per month
    projects: int
    pitch: str


PLANS: dict[str, Plan] = {
    "free": Plan("free", "Free", 0, 20, 5.0, 1,
                 "Try Proofline on one application, with the sample shop."),
    "team": Plan("team", "Team", 49, 300, 60.0, 5,
                 "A team testing its staging apps on every pull request and every night."),
    "business": Plan("business", "Business", 199, 1500, 300.0, 25,
                     "Several teams, many applications, Jira or Linear, a longer history."),
}  # fmt: skip


class UsageLimitError(PolicyViolation):
    """The organization has used its month's runs or budget."""


@dataclass(frozen=True)
class Usage:
    plan: Plan
    runs: int
    spent_usd: float
    cap_usd: float
    resets: datetime

    @property
    def runs_left(self) -> int:
        return max(0, self.plan.runs - self.runs)

    @property
    def usd_left(self) -> float:
        return max(0.0, self.cap_usd - self.spent_usd)

    @property
    def runs_percent(self) -> int:
        return min(100, round(100 * self.runs / self.plan.runs)) if self.plan.runs else 100

    @property
    def usd_percent(self) -> int:
        return min(100, round(100 * self.spent_usd / self.cap_usd)) if self.cap_usd else 100


def plan_of(org: Organization) -> Plan:
    return PLANS.get(org.plan or "free", PLANS["free"])


def month_start(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def next_month(now: datetime) -> datetime:
    start = month_start(now)
    return (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )


async def usage(repo: Repository, org: Organization, now: datetime | None = None) -> Usage:
    now = now or datetime.now(UTC)
    plan = plan_of(org)
    async with repo.session() as s:
        row = (
            await s.execute(
                select(func.count(Run.id), func.coalesce(func.sum(Run.cost_usd), 0.0)).where(
                    Run.org_id == org.id, Run.created_at >= month_start(now)
                )
            )
        ).one()
    cap = min(plan.model_usd, org.usd_cap) if org.usd_cap is not None else plan.model_usd
    return Usage(plan, int(row[0]), float(row[1]), cap, next_month(now))


async def platform_left(repo: Repository, ceiling: float, now: datetime) -> float:
    """What is left this month of the operator's ceiling for all customers together."""
    with tenancy.system():
        async with repo.session() as s:
            spent = await s.scalar(
                select(func.coalesce(func.sum(Run.cost_usd), 0.0)).where(
                    Run.org_id != tenancy.DEFAULT_ORG, Run.created_at >= month_start(now)
                )
            )
            erased = await s.scalar(
                select(func.coalesce(func.sum(ErasedSpend.usd), 0.0)).where(
                    ErasedSpend.at >= month_start(now)
                )
            )
    return max(0.0, ceiling - float(spent or 0.0) - float(erased or 0.0))


async def check(
    repo: Repository,
    org: Organization,
    now: datetime | None = None,
    *,
    ceiling: float | None = None,
) -> float | None:
    """Refuse a run over the month's limits; else the budget left (None: no limit)."""
    if org.id == tenancy.DEFAULT_ORG:
        return None
    used = await usage(repo, org, now)
    if used.runs_left <= 0:
        raise UsageLimitError(
            f"{org.name} has used its {used.plan.runs} runs for this month "
            f"({used.plan.name} plan). Runs start again on {used.resets:%d %B}, or upgrade "
            "the plan in Settings → Usage."
        )
    if used.usd_left <= 0.01:
        raise UsageLimitError(
            f"{org.name} has used its ${used.cap_usd:.2f} model budget for this month. "
            f"It resets on {used.resets:%d %B}; an owner can raise the cap in Settings → Usage."
        )
    if ceiling is None:
        return used.usd_left
    left = await platform_left(repo, ceiling, now or datetime.now(UTC))
    if left <= 0.01:
        raise UsageLimitError(
            "This Proofline deployment has reached its model budget for the month. "
            f"Runs start again on {used.resets:%d %B}."
        )
    return min(used.usd_left, left)
