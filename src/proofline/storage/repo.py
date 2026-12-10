"""Repository: every database read and write goes through here.

Leases make runs crash-safe: a worker owns a run only while its lease is fresh.
Claiming is a single conditional UPDATE (compare-and-set), so it is atomic on
PostgreSQL and SQLite alike and two workers can never own the same run.

Tenancy (tenancy.py): every session reads the current scope. Queries on customer
tables are filtered to the organization, new rows are stamped with it, and on
PostgreSQL the transaction runs as ``proofline_app`` with ``app.org_id`` set, so
row-level security applies even to SQL that forgets a filter.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import CursorResult, delete, event, or_, select, text, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from proofline import tenancy
from proofline.orchestrator.states import PARKED, TERMINAL, RunState, check_transition
from proofline.storage.models import (
    ApiKey,
    Approval,
    AuditEvent,
    Base,
    BugReport,
    Failure,
    Invitation,
    Organization,
    Project,
    Run,
    RunEvent,
    SandboxJob,
    StoryWork,
    TestFile,
    utcnow,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


class RunNotFoundError(KeyError):
    pass


APP_ROLE = "proofline_app"  # created by migration 0005; subject to row-level security
TENANT_MODELS: tuple[type[Base], ...] = (
    Run, RunEvent, StoryWork, TestFile, Failure, BugReport, Approval, Project, ApiKey, Invitation,
    AuditEvent,
)  # fmt: skip


class TenantSession(Session):
    """Sessions of the repository; the listeners below apply the tenancy scope."""


@event.listens_for(TenantSession, "do_orm_execute")
def _filter_to_scope(state: ORMExecuteState) -> None:
    org = tenancy.org_id()
    if org is None or state.is_column_load or state.is_relationship_load:
        return
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(
            *(
                with_loader_criteria(model, lambda cls: cls.org_id == org, include_aliases=True)
                for model in TENANT_MODELS
            )
        )


def _run_org(session: Session, run_id: str) -> str:
    """The organization of a run: pending in this flush, already loaded, or stored."""
    for obj in (*session.new, *session.identity_map.values()):
        if isinstance(obj, Run) and obj.id == run_id and obj.org_id:
            return obj.org_id
    with session.no_autoflush:
        return session.execute(select(Run.org_id).where(Run.id == run_id)).scalar_one()


@event.listens_for(TenantSession, "before_flush")
def _stamp_org(session: Session, _context: Any, _instances: Any) -> None:
    org = tenancy.org_id()
    for obj in session.new:
        if not isinstance(obj, TENANT_MODELS):
            continue
        current = getattr(obj, "org_id", None)
        if org is not None:
            if current not in (None, org):
                raise tenancy.TenancyError("refusing to write a row for another organization")
            obj.org_id = org  # type: ignore[attr-defined]
        elif current is None:
            run_id = getattr(obj, "run_id", None)
            if run_id is None:
                raise tenancy.TenancyError(f"{type(obj).__name__} needs an organization")
            obj.org_id = _run_org(session, run_id)  # type: ignore[attr-defined]


def new_run_id() -> str:
    return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def make_engine(url: str) -> AsyncEngine:
    if url.startswith("sqlite"):
        # One shared connection pool per file; SQLite serialises writers itself.
        return create_async_engine(url, connect_args={"timeout": 30})
    return create_async_engine(url, pool_pre_ping=True)


class Repository:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self._sessions = async_sessionmaker(
            engine, expire_on_commit=False, sync_session_class=TenantSession
        )
        self._postgres = engine.dialect.name == "postgresql"

    async def create_schema(self) -> None:
        """For tests and local SQLite. Deployments use Alembic migrations."""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with self.session() as s:  # what migration 0005 inserts
            if await s.get(Organization, tenancy.DEFAULT_ORG) is None:
                s.add(Organization(id=tenancy.DEFAULT_ORG, slug="default", name="Default"))

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self._sessions() as session, session.begin():
            if self._postgres:
                # Local to this transaction: the role that row-level security applies
                # to, and the organization (or system scope) the policies compare with.
                await session.execute(
                    text(
                        "SELECT set_config('role', :role, true), "
                        "set_config('app.org_id', :org, true), "
                        "set_config('app.scope', :scope, true)"
                    ),
                    {
                        "role": APP_ROLE,
                        "org": tenancy.org_id() or "",
                        "scope": "system" if tenancy.is_system() else "tenant",
                    },
                )
            yield session

    # -- runs ---------------------------------------------------------------

    async def create_run(
        self,
        target: str,
        config: dict[str, Any],
        *,
        org_id: str | None = None,
        project_id: str | None = None,
    ) -> Run:
        run = Run(
            id=new_run_id(),
            org_id=org_id or tenancy.org_id() or tenancy.DEFAULT_ORG,
            project_id=project_id,
            target=target,
            state=RunState.QUEUED,
            config=config,
        )
        async with self.session() as s:
            s.add(run)
            s.add(RunEvent(run_id=run.id, kind="created", to_state=RunState.QUEUED, detail=config))
        return run

    async def get_run(self, run_id: str) -> Run:
        async with self.session() as s:
            run = await s.get(Run, run_id)
        if run is None:
            raise RunNotFoundError(run_id)
        return run

    async def list_runs(self, limit: int = 50, *, project_id: str | None = None) -> list[Run]:
        query = select(Run).order_by(Run.created_at.desc()).limit(limit)
        if project_id is not None:
            query = query.where(Run.project_id == project_id)
        async with self.session() as s:
            return list(await s.scalars(query))

    async def waiting_runs(self) -> list[Run]:
        """Runs parked for a human decision, oldest first, however many runs came after."""
        parked = [state.value for state in PARKED]
        async with self.session() as s:
            rows = await s.scalars(
                select(Run).where(Run.state.in_(parked)).order_by(Run.created_at)
            )
            return list(rows)

    async def events(self, run_id: str) -> list[RunEvent]:
        async with self.session() as s:
            rows = await s.scalars(
                select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.id)
            )
            return list(rows)

    async def transition(
        self, run_id: str, target: RunState, *, reason: str | None = None, **detail: Any
    ) -> Run:
        async with self.session() as s:
            run = await s.get(Run, run_id, with_for_update=True)
            if run is None:
                raise RunNotFoundError(run_id)
            current = RunState(run.state)
            check_transition(current, target)
            run.state = target
            now = utcnow()
            if current is RunState.QUEUED:
                run.started_at = now
            if target in TERMINAL:
                run.finished_at = now
                run.stop_reason = reason
                run.lease_owner = None
                run.lease_expires_at = None
            if reason is not None:
                detail["reason"] = reason
            s.add(
                RunEvent(
                    run_id=run_id,
                    kind="transition",
                    from_state=current,
                    to_state=target,
                    detail=detail,
                )
            )
        return run

    async def update_run(self, run_id: str, **fields: Any) -> None:
        async with self.session() as s:
            await s.execute(update(Run).where(Run.id == run_id).values(**fields))

    async def add_cost(self, run_id: str, agent: str, usd: float) -> None:
        """Called after every LLM call, so spend survives a crash."""
        async with self.session() as s:
            run = await s.get(Run, run_id, with_for_update=True)
            if run is None:
                raise RunNotFoundError(run_id)
            by_agent = dict(run.cost_by_agent or {})
            by_agent[agent] = by_agent.get(agent, 0.0) + usd
            run.cost_by_agent = by_agent
            run.cost_usd = (run.cost_usd or 0.0) + usd
            run.llm_calls = (run.llm_calls or 0) + 1

    async def record(self, run_id: str, kind: str, **detail: Any) -> None:
        async with self.session() as s:
            s.add(RunEvent(run_id=run_id, kind=kind, detail=detail))

    async def request_cancel(self, run_id: str) -> Run:
        async with self.session() as s:
            run = await s.get(Run, run_id, with_for_update=True)
            if run is None:
                raise RunNotFoundError(run_id)
            state = RunState(run.state)
            if state not in TERMINAL and not run.cancel_requested:
                run.cancel_requested = True
                s.add(RunEvent(run_id=run_id, kind="cancel_requested"))
                if state is RunState.QUEUED or state in PARKED:
                    # No worker is driving it (and none may come): it ends now.
                    run.state, run.stop_reason = RunState.CANCELLED, "cancel requested"
                    run.finished_at = utcnow()
                    s.add(
                        RunEvent(
                            run_id=run_id, kind="transition", from_state=state,
                            to_state=RunState.CANCELLED, detail={"reason": "cancel requested"},
                        )
                    )  # fmt: skip
        return run

    # -- leases -------------------------------------------------------------

    async def claim(self, owner: str, lease_s: float, run_id: str | None = None) -> Run | None:
        """Claim one queued run, or one whose owner stopped renewing its lease."""
        now = utcnow()
        async with self.session() as s:
            query = select(Run.id).where(
                Run.state.not_in([str(t) for t in TERMINAL | PARKED]),
                or_(Run.lease_expires_at.is_(None), Run.lease_expires_at < now),
            )
            if run_id is not None:
                query = query.where(Run.id == run_id)
            candidates = await s.scalars(query.order_by(Run.created_at).limit(5))
            ids = list(candidates)
        for candidate in ids:
            async with self.session() as s:
                result: CursorResult[Any] = await s.execute(  # type: ignore[assignment]
                    update(Run)
                    .where(
                        Run.id == candidate,
                        or_(Run.lease_expires_at.is_(None), Run.lease_expires_at < now),
                    )
                    .values(
                        lease_owner=owner,
                        lease_expires_at=now + timedelta(seconds=lease_s),
                        attempts=Run.attempts + 1,
                    )
                )
                if result.rowcount == 1:
                    run = await s.get(Run, candidate, populate_existing=True)
                    assert run is not None
                    kind = "claimed" if run.attempts == 1 else "resumed"
                    s.add(
                        RunEvent(
                            run_id=candidate, kind=kind, detail={"owner": owner, "state": run.state}
                        )
                    )
                    return run
        return None

    async def renew(self, run_id: str, owner: str, lease_s: float) -> bool:
        """Extend the lease. False means another worker took the run over."""
        async with self.session() as s:
            result: CursorResult[Any] = await s.execute(  # type: ignore[assignment]
                update(Run)
                .where(Run.id == run_id, Run.lease_owner == owner)
                .values(lease_expires_at=utcnow() + timedelta(seconds=lease_s))
            )
            return result.rowcount == 1

    async def release(self, run_id: str, owner: str) -> None:
        """Give the run back immediately (graceful shutdown): it resumes elsewhere."""
        async with self.session() as s:
            await s.execute(
                update(Run)
                .where(Run.id == run_id, Run.lease_owner == owner)
                .values(lease_owner=None, lease_expires_at=None)
            )
            s.add(RunEvent(run_id=run_id, kind="released", detail={"owner": owner}))

    # -- authoring ------------------------------------------------------------

    async def story_status(self, run_id: str) -> dict[str, StoryWork]:
        async with self.session() as s:
            rows = await s.scalars(select(StoryWork).where(StoryWork.run_id == run_id))
            return {w.story_id: w for w in rows}

    async def save_story(
        self,
        run_id: str,
        story_id: str,
        *,
        files: dict[str, str],
        case_ids: dict[str, list[str]],
        error: str | None = None,
    ) -> None:
        """Store a story's test files and status in one transaction."""
        async with self.session() as s:
            await s.execute(
                delete(TestFile).where(TestFile.run_id == run_id, TestFile.story_id == story_id)
            )
            for path, content in files.items():
                s.add(TestFile(run_id=run_id, path=path, story_id=story_id, content=content))
            await s.merge(
                StoryWork(
                    run_id=run_id,
                    story_id=story_id,
                    status="failed" if error else "done",
                    error=error,
                    case_ids=case_ids,
                )
            )

    async def test_files(self, run_id: str) -> dict[str, str]:
        async with self.session() as s:
            rows = await s.scalars(
                select(TestFile).where(TestFile.run_id == run_id).order_by(TestFile.path)
            )
            return {f.path: f.content for f in rows}

    async def replace_test_file(self, run_id: str, path: str, content: str) -> None:
        async with self.session() as s:
            row = await s.get(TestFile, (run_id, path))
            if row is None:
                raise KeyError(path)
            row.content = content

    # -- triage, bug reports, approvals ------------------------------------------

    async def add_failure(self, run_id: str, **fields: Any) -> Failure:
        failure = Failure(run_id=run_id, **fields)
        async with self.session() as s:
            s.add(failure)
        return failure

    async def failures(self, run_id: str) -> list[Failure]:
        async with self.session() as s:
            rows = await s.scalars(
                select(Failure).where(Failure.run_id == run_id).order_by(Failure.id)
            )
            return list(rows)

    async def update_failure(self, failure_id: int, **fields: Any) -> None:
        async with self.session() as s:
            await s.execute(update(Failure).where(Failure.id == failure_id).values(**fields))

    async def add_bug_report(self, run_id: str, **fields: Any) -> BugReport:
        report = BugReport(run_id=run_id, **fields)
        async with self.session() as s:
            s.add(report)
        return report

    async def bug_reports(self, run_id: str) -> list[BugReport]:
        async with self.session() as s:
            rows = await s.scalars(
                select(BugReport).where(BugReport.run_id == run_id).order_by(BugReport.id)
            )
            return list(rows)

    async def get_bug_report(self, report_id: int) -> BugReport:
        async with self.session() as s:
            report = await s.get(BugReport, report_id)
        if report is None:
            raise KeyError(report_id)
        return report

    async def update_bug_report(self, report_id: int, **fields: Any) -> None:
        async with self.session() as s:
            await s.execute(update(BugReport).where(BugReport.id == report_id).values(**fields))

    async def add_approval(self, run_id: str, **fields: Any) -> Approval:
        approval = Approval(run_id=run_id, **fields)
        async with self.session() as s:
            s.add(approval)
            s.add(
                RunEvent(
                    run_id=run_id,
                    kind=f"{fields['decision']}d",
                    detail={k: fields.get(k) for k in ("kind", "item_id", "approver")},
                )
            )
        return approval

    async def approvals(self, run_id: str) -> list[Approval]:
        async with self.session() as s:
            rows = await s.scalars(
                select(Approval).where(Approval.run_id == run_id).order_by(Approval.id)
            )
            return list(rows)

    async def copy_suite(self, source_id: str, target_id: str) -> None:
        """Plan, site map, test files and story status from one run to another."""
        source = await self.get_run(source_id)
        async with self.session() as s:
            target = await s.get(Run, target_id, with_for_update=True)
            if target is None:
                raise RunNotFoundError(target_id)
            target.plan, target.sitemap = source.plan, source.sitemap
            files = await s.scalars(select(TestFile).where(TestFile.run_id == source_id))
            for f in files:
                s.add(
                    TestFile(run_id=target_id, path=f.path, story_id=f.story_id, content=f.content)
                )
            work = await s.scalars(select(StoryWork).where(StoryWork.run_id == source_id))
            for w in work:
                s.add(
                    StoryWork(
                        run_id=target_id,
                        story_id=w.story_id,
                        status=w.status,
                        error=w.error,
                        case_ids=w.case_ids,
                    )
                )
            s.add(RunEvent(run_id=target_id, kind="suite_copied", detail={"from": source_id}))

    async def copy_stories(self, source_id: str, target_id: str, keys: list[str]) -> None:
        """Test files and finished story work of some stories, from one run to another."""
        wanted = set(keys)
        async with self.session() as s:
            files = await s.scalars(select(TestFile).where(TestFile.run_id == source_id))
            for f in files:
                if f.story_id in wanted:
                    s.add(
                        TestFile(
                            run_id=target_id, path=f.path, story_id=f.story_id, content=f.content
                        )
                    )
            work = await s.scalars(select(StoryWork).where(StoryWork.run_id == source_id))
            for w in work:
                if w.story_id in wanted:
                    s.add(
                        StoryWork(
                            run_id=target_id, story_id=w.story_id, status=w.status,
                            error=w.error, case_ids=w.case_ids,
                        )
                    )  # fmt: skip

    # -- remote sandbox jobs ------------------------------------------------------

    async def add_sandbox_job(
        self, job_id: str, token_sha256: str, label: str, suite: bytes
    ) -> None:
        async with self.session() as s:
            s.add(SandboxJob(id=job_id, token_sha256=token_sha256, label=label, suite=suite))

    async def get_sandbox_job(self, job_id: str) -> SandboxJob:
        async with self.session() as s:
            job = await s.get(SandboxJob, job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    async def finish_sandbox_job(self, job_id: str, result: dict[str, Any]) -> bool:
        """Store the result once; a second post for the same job is refused."""
        async with self.session() as s:
            job = await s.get(SandboxJob, job_id, with_for_update=True)
            if job is None or job.status != "pending":
                return False
            job.status, job.result = "done", result
            return True
