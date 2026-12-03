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


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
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
    path: Mapped[str] = mapped_column(String(255), primary_key=True)
    story_id: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)


class Failure(Base):
    """One failing test and what triage concluded about it."""

    __tablename__ = "failures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # plan | issue | test_pr
    item_id: Mapped[str] = mapped_column(String(40))
    decision: Mapped[str] = mapped_column(String(10))  # approve | reject
    approver: Mapped[str] = mapped_column(String(80))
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
