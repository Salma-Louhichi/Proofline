"""Database schema. Portable across PostgreSQL (deployments) and SQLite (local, tests)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Dialect,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Stored as naive UTC, returned as aware UTC, on every database.

    SQLite drops time zones, which would break lease comparisons and arithmetic
    between stored and current times.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetimes are not accepted; use UTC-aware values")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, datetime: UTCDateTime()}  # noqa: RUF012


ORG_ID = "organizations.id"


def org_column() -> Mapped[str]:
    """The owning organization. Filled from the current scope (tenancy.py) when omitted."""
    return mapped_column(ForeignKey(ORG_ID, ondelete="CASCADE"), index=True)


# -- organizations, people, access ---------------------------------------------


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # Slack or Teams incoming webhook (notify.py), the address sealed.
    notify_kind: Mapped[str | None] = mapped_column(String(10), default=None)
    notify_sealed: Mapped[str | None] = mapped_column(Text, default=None)
    # The plan (usage.PLANS) and its Stripe subscription; an owner's lower budget cap.
    plan: Mapped[str] = mapped_column(String(16), default="free")
    plan_status: Mapped[str | None] = mapped_column(String(16), default=None)
    usd_cap: Mapped[float | None] = mapped_column(Float, default=None)
    stripe_customer: Mapped[str | None] = mapped_column(String(64), default=None)
    stripe_subscription: Mapped[str | None] = mapped_column(String(64), default=None)
    # Finished runs older than this are deleted (retention.py); None keeps them.
    retention_days: Mapped[int | None] = mapped_column(Integer, default=None)


class User(Base):
    """A person, as their identity provider knows them (issuer + subject)."""

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("issuer", "subject"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(200))
    subject: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(254), index=True)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(default=None)


class Membership(Base):
    __tablename__ = "memberships"

    org_id: Mapped[str] = mapped_column(ForeignKey(ORG_ID, ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(12))  # owner | admin | reviewer | viewer
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Invitation(Base):
    """A pending membership: accepted when someone signs in with this email."""

    __tablename__ = "invitations"
    __table_args__ = (UniqueConstraint("org_id", "email"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = org_column()
    email: Mapped[str] = mapped_column(String(254), index=True)
    role: Mapped[str] = mapped_column(String(12))
    invited_by: Mapped[str | None] = mapped_column(String(32), default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class WebSession(Base):
    """A signed-in browser. The cookie holds a random id; only its hash is stored."""

    __tablename__ = "web_sessions"

    id_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    org_id: Mapped[str | None] = mapped_column(
        ForeignKey(ORG_ID, ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime] = mapped_column()


class ApiKey(Base):
    """A REST API key for one organization. Only the SHA-256 of the secret is stored."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    org_id: Mapped[str] = org_column()
    name: Mapped[str] = mapped_column(String(60))
    prefix: Mapped[str] = mapped_column(String(16))  # shown in the UI: pl_ab12cd34…
    secret_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[str | None] = mapped_column(String(32), default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(default=None)


class Project(Base):
    """An application an organization tests. No run starts before its domain is verified."""

    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("org_id", "slug"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    org_id: Mapped[str] = org_column()
    slug: Mapped[str] = mapped_column(String(63))
    name: Mapped[str] = mapped_column(String(80))
    base_url: Mapped[str] = mapped_column(String(300))
    test_env: Mapped[bool] = mapped_column(Boolean, default=False)
    stories: Mapped[str] = mapped_column(Text)  # YAML
    openapi: Mapped[str] = mapped_column(Text)  # JSON
    verification_token: Mapped[str] = mapped_column(String(64))
    verified_at: Mapped[datetime | None] = mapped_column(default=None)
    verified_host: Mapped[str | None] = mapped_column(String(253), default=None)
    verified_by: Mapped[str | None] = mapped_column(String(16), default=None)  # dns | http
    # How tests sign in (sealing.py: encrypted, bound to the organization), and its
    # mode in clear ("header" | "login") so pages can say so without decrypting.
    access_sealed: Mapped[str | None] = mapped_column(Text, default=None)
    access_mode: Mapped[str | None] = mapped_column(String(10), default=None)
    # Where approved bugs go (TrackerConfig, no secret) and its token, sealed.
    tracker: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    tracker_sealed: Mapped[str | None] = mapped_column(Text, default=None)
    # Scheduled runs (scheduling.py): "daily" | "weekdays" at an hour, UTC.
    schedule: Mapped[str | None] = mapped_column(String(10), default=None)
    schedule_hour: Mapped[int | None] = mapped_column(Integer, default=None)
    last_scheduled_at: Mapped[datetime | None] = mapped_column(default=None)
    created_by: Mapped[str | None] = mapped_column(String(32), default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


# -- runs ------------------------------------------------------------------------


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    org_id: Mapped[str] = org_column()
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), default=None, index=True
    )
    target: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), index=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(default=None)
    finished_at: Mapped[datetime | None] = mapped_column(default=None)
    stop_reason: Mapped[str | None] = mapped_column(Text, default=None)

    plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    sitemap: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    execution: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    report: Mapped[str | None] = mapped_column(Text, default=None)

    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    cost_by_agent: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)

    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    lease_owner: Mapped[str | None] = mapped_column(String(80), default=None)
    lease_expires_at: Mapped[datetime | None] = mapped_column(default=None)
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class RunEvent(Base):
    """Append-only audit trail: every transition, claim, cancel request and error."""

    __tablename__ = "run_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = org_column()
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(default=utcnow)
    kind: Mapped[str] = mapped_column(String(32))
    from_state: Mapped[str | None] = mapped_column(String(20), default=None)
    to_state: Mapped[str | None] = mapped_column(String(20), default=None)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class StoryWork(Base):
    """Authoring progress per story, so a resumed run skips finished stories."""

    __tablename__ = "story_work"

    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True)
    org_id: Mapped[str] = org_column()
    story_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))  # done | failed
    error: Mapped[str | None] = mapped_column(Text, default=None)
    case_ids: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class TestFile(Base):
    """Generated test modules. The database, not the disk, is the source of truth."""

    __tablename__ = "test_files"
    __test__ = False

    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True)
    org_id: Mapped[str] = org_column()
    path: Mapped[str] = mapped_column(String(255), primary_key=True)
    story_id: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)


class Failure(Base):
    """One failing test and what triage concluded about it."""

    __tablename__ = "failures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = org_column()
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[str] = mapped_column(String(300))
    case_id: Mapped[str | None] = mapped_column(String(16), default=None)
    message: Mapped[str | None] = mapped_column(Text, default=None)
    reruns: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # {"outcomes": [...]}
    # product_bug | test_bug | flaky | environment
    verdict: Mapped[str | None] = mapped_column(String(20), default=None)
    confidence: Mapped[float | None] = mapped_column(Float, default=None)
    summary: Mapped[str | None] = mapped_column(Text, default=None)
    decided_by: Mapped[str | None] = mapped_column(
        String(40), default=None
    )  # rules | analyst | human
    # open | repaired | confirmed | needs_human | dismissed
    status: Mapped[str] = mapped_column(String(20), default="open")
    repair_attempts: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class BugReport(Base):
    __tablename__ = "bug_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = org_column()
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    failure_id: Mapped[int | None] = mapped_column(ForeignKey("failures.id"), default=None)
    title: Mapped[str] = mapped_column(String(200))
    severity: Mapped[str] = mapped_column(String(10))  # critical | major | minor
    story_id: Mapped[str | None] = mapped_column(String(16), default=None)
    criterion_id: Mapped[str | None] = mapped_column(String(16), default=None)
    body: Mapped[str] = mapped_column(Text)  # Markdown: steps, expected, actual, evidence
    attachments: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # {"files": [...]}
    # draft | approved | rejected | filed
    status: Mapped[str] = mapped_column(String(12), default="draft")
    issue_url: Mapped[str | None] = mapped_column(String(300), default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Approval(Base):
    """A human decision on one item, with the signed token that proves it."""

    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = org_column()
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # plan | issue | test_pr
    item_id: Mapped[str] = mapped_column(String(40))
    decision: Mapped[str] = mapped_column(String(10))  # approve | reject
    approver: Mapped[str] = mapped_column(String(80))
    user_id: Mapped[str | None] = mapped_column(String(32), default=None)  # signed-in reviewer
    reason: Mapped[str | None] = mapped_column(Text, default=None)
    content_sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    token: Mapped[str | None] = mapped_column(Text, default=None)
    decided_at: Mapped[datetime] = mapped_column(default=utcnow)


class SandboxJob(Base):
    """A test batch executed remotely (Azure Container Apps Job). The runner fetches the
    suite and posts its results with a one-off token; only its hash is stored."""

    __tablename__ = "sandbox_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    token_sha256: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(120))
    suite: Mapped[bytes] = mapped_column(LargeBinary)  # gzipped tar of the tests folder
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | done
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class AuditEvent(Base):
    """Who did what, when, in an organization (audit.py). Append-only."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = org_column()
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(120))  # an email, "api key: <name>", "system"
    action: Mapped[str] = mapped_column(String(48), index=True)
    target: Mapped[str] = mapped_column(String(200), default="")
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class DemoRequest(Base):
    """Someone asked for a demo on the public site (not tied to an organization)."""

    __tablename__ = "demo_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(default=utcnow)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(254))
    company: Mapped[str] = mapped_column(String(120))
    team_size: Mapped[str] = mapped_column(String(20), default="")
    message: Mapped[str] = mapped_column(Text, default="")


class ErasedSpend(Base):
    """What a deleted organization had spent on models this month: an amount and a
    date, nothing about whose. Without it, deleting an organization would reset the
    operator's monthly ceiling (usage.py)."""

    __tablename__ = "erased_spend"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(default=utcnow)
    usd: Mapped[float] = mapped_column(Float)
