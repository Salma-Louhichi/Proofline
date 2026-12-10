"""REST API. Every route except /api/health needs ``Authorization: Bearer <key>``.

The key is an organization's API key (``pl_...``, created in Settings → API keys),
and every route then acts for that organization only. ``PROOFLINE_API_TOKEN`` still
works and acts for the default organization (local use, the benchmark).

Run with ``proofline api`` (uvicorn). The API only writes to the database; a
separate worker process picks up queued runs.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Self

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, model_validator

from proofline import __version__, audit, projects, review, tenancy
from proofline.api import sandbox as sandbox_routes
from proofline.config import Settings
from proofline.guardrails import PolicyViolation
from proofline.llm.pricing import UnknownModelPriceError
from proofline.orchestrator.runconfig import RunOptions, build_run_config
from proofline.storage.accounts import API_KEY_PREFIX
from proofline.storage.models import Run
from proofline.storage.repo import RunNotFoundError
from proofline.web import routes as web_routes
from proofline.wiring import App, build_app

_bearer = HTTPBearer(auto_error=False)


class Decided(BaseModel):
    decision: review.Decision
    approver: str = Field(default="api", min_length=1, max_length=60)
    reason: str | None = Field(default=None, max_length=1000)


class PlanDecision(Decided):
    plan: dict[str, Any] | None = Field(default=None, description="An edited plan (optional).")


class BugDecision(Decided):
    title: str | None = Field(default=None, max_length=120)
    body: str | None = Field(default=None, max_length=20000)


class VerdictIn(BaseModel):
    verdict: review.HumanVerdict
    approver: str = Field(default="api", min_length=1, max_length=60)


class RunCreate(RunOptions):
    project: str | None = Field(
        default=None,
        max_length=63,
        examples=["checkout"],
        description="Slug of one of your organization's projects (its domain must be verified).",
    )
    target: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        examples=["shoplite"],
        description="A target registered in targets.yaml (the default organization only).",
    )

    @model_validator(mode="after")
    def _one_of(self) -> Self:
        if (self.project is None) == (self.target is None):
            raise ValueError("give exactly one of 'project' or 'target'")
        return self


class RunSummaryOut(BaseModel):
    id: str
    target: str
    state: str
    created_at: datetime
    finished_at: datetime | None
    cost_usd: float
    stop_reason: str | None
    cancel_requested: bool

    @classmethod
    def of(cls, run: Run) -> RunSummaryOut:
        return cls(
            id=run.id,
            target=run.target,
            state=run.state,
            created_at=run.created_at,
            finished_at=run.finished_at,
            cost_usd=round(run.cost_usd, 6),
            stop_reason=run.stop_reason,
            cancel_requested=run.cancel_requested,
        )


class EventOut(BaseModel):
    at: datetime
    kind: str
    from_state: str | None
    to_state: str | None
    detail: dict[str, Any]


class RunOut(RunSummaryOut):
    config: dict[str, Any]
    started_at: datetime | None
    cost_by_agent: dict[str, float]
    llm_calls: int
    attempts: int
    plan_cases: int | None
    stories: dict[str, str] = Field(description="Authoring status per story.")
    summary: dict[str, Any] | None = Field(description="Execution summary, once executed.")
    events: list[EventOut]


def get_app(request: Request) -> App:
    state: App = request.app.state.proofline
    return state


AppDep = Annotated[App, Depends(get_app)]


@dataclass(frozen=True)
class Caller:
    """Who called the API: an organization, through one of its keys (or the API token)."""

    org_id: str
    label: str
    key_id: str | None = None


async def require_caller(
    app: AppDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Caller:
    """Authenticate, then scope the rest of the request to the caller's organization."""
    given = credentials.credentials if credentials else ""
    caller: Caller | None = None
    if given.startswith(API_KEY_PREFIX):
        key = await app.accounts.resolve_api_key(given)
        if key is not None:
            caller = Caller(org_id=key.org_id, label=f"api key {key.name}", key_id=key.id)
    elif app.settings.api_token is not None and secrets.compare_digest(
        given.encode(), app.settings.api_token.get_secret_value().encode()
    ):
        caller = Caller(org_id=tenancy.DEFAULT_ORG, label="api token")
    if caller is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "invalid or missing API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    tenancy.enter(caller.org_id)
    return caller


CallerDep = Annotated[Caller, Depends(require_caller)]
Auth = Depends(require_caller)


def create_app(app_state: App | None = None, settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(api: FastAPI) -> AsyncIterator[None]:
        state = app_state or await build_app(settings)
        api.state.proofline = state
        yield
        if app_state is None:
            await state.close()

    api = FastAPI(
        title="Proofline API",
        version=__version__,
        description="Create, inspect and cancel Proofline runs.",
        lifespan=lifespan,
    )

    async def load(app: App, run_id: str) -> Run:
        try:
            return await app.repo.get_run(run_id)
        except RunNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found") from exc

    @api.get("/api/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @api.post("/api/runs", status_code=status.HTTP_201_CREATED, tags=["runs"])
    async def create_run(body: RunCreate, app: AppDep, caller: CallerDep) -> RunSummaryOut:
        """Queue a run of a project (or a registered target). A worker picks it up;
        poll GET /api/runs/{id} for progress."""
        try:
            if body.project is not None:
                project = await app.accounts.get_project(caller.org_id, body.project)
                org = await app.accounts.get_org(caller.org_id)
                if project is None or org is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
                run = await projects.start_run(app.repo, app.settings, project, org, body)
                await audit.record(app.repo, org.id, caller.label, "run.started", f"run {run.id}",
                                   project=project.slug)  # fmt: skip
                return RunSummaryOut.of(run)
            assert body.target is not None
            if caller.org_id != tenancy.DEFAULT_ORG:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, "registered targets belong to the default "
                    "organization; start runs of your projects with 'project'"
                )  # fmt: skip
            target = app.registry.get(body.target)
            config = build_run_config(target, app.settings, body)
        except (PolicyViolation, UnknownModelPriceError) as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        return RunSummaryOut.of(await app.repo.create_run(target.name, config))

    @api.get("/api/runs", dependencies=[Auth], tags=["runs"])
    async def list_runs(app: AppDep, limit: int = 50) -> list[RunSummaryOut]:
        return [RunSummaryOut.of(r) for r in await app.repo.list_runs(min(max(limit, 1), 200))]

    @api.get("/api/runs/{run_id}", dependencies=[Auth], tags=["runs"])
    async def get_run(run_id: str, app: AppDep) -> RunOut:
        run = await load(app, run_id)
        work = await app.repo.story_status(run_id)
        events = await app.repo.events(run_id)
        summary = (run.execution or {}).get("summary") if run.execution else None
        return RunOut(
            **RunSummaryOut.of(run).model_dump(),
            config={k: v for k, v in run.config.items() if k != "inputs"},
            started_at=run.started_at,
            cost_by_agent={k: round(v, 6) for k, v in (run.cost_by_agent or {}).items()},
            llm_calls=run.llm_calls,
            attempts=run.attempts,
            plan_cases=len(run.plan["cases"]) if run.plan else None,
            stories={s: w.status for s, w in sorted(work.items())},
            summary=summary,
            events=[
                EventOut(
                    at=e.at,
                    kind=e.kind,
                    from_state=e.from_state,
                    to_state=e.to_state,
                    detail=e.detail,
                )
                for e in events
            ],
        )

    @api.get("/api/runs/{run_id}/results", dependencies=[Auth], tags=["runs"])
    async def get_results(run_id: str, app: AppDep) -> list[dict[str, Any]]:
        """Every executed test case with its outcome and failure message."""
        run = await load(app, run_id)
        if not run.execution:
            raise HTTPException(status.HTTP_409_CONFLICT, f"run is {run.state}, not executed yet")
        cases: list[dict[str, Any]] = run.execution.get("cases", [])
        return cases

    @api.get(
        "/api/runs/{run_id}/report",
        dependencies=[Auth],
        tags=["runs"],
        response_class=PlainTextResponse,
    )
    async def get_report(run_id: str, app: AppDep) -> PlainTextResponse:
        run = await load(app, run_id)
        if not run.report:
            raise HTTPException(status.HTTP_409_CONFLICT, f"run is {run.state}, no report yet")
        return PlainTextResponse(run.report, media_type="text/markdown; charset=utf-8")

    @api.post(
        "/api/runs/{run_id}/cancel",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Auth],
        tags=["runs"],
    )
    async def cancel_run(run_id: str, app: AppDep, caller: CallerDep) -> RunSummaryOut:
        """Ask the worker to stop the run and remove its sandbox containers."""
        await load(app, run_id)
        run = await app.repo.request_cancel(run_id)
        await audit.record(app.repo, caller.org_id, caller.label, "run.cancelled", f"run {run_id}")
        return RunSummaryOut.of(run)

    # -- review (gate 1 and gate 2) ------------------------------------------

    def person_only(caller: Caller) -> None:
        """Approvals belong to people: an organization's key is a machine, and a name
        typed into a request proves nothing. The operator's API token may decide for
        the default organization (local use, the CLI)."""
        if caller.key_id is not None:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "API keys start and read runs; a signed-in reviewer decides, at /review/<run id>",
            )

    async def decided(app: App, caller: Caller, action: str, target: str, by: str) -> None:
        await audit.record(app.repo, caller.org_id, caller.label, action, target, named=by)

    async def guarded(call: Any) -> Any:
        try:
            return await call
        except review.ReviewError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        except (RunNotFoundError, KeyError) as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from exc

    @api.get("/api/runs/{run_id}/review", dependencies=[Auth], tags=["review"])
    async def get_review(run_id: str, app: AppDep) -> review.ReviewState:
        """Everything waiting for a human: plan, bug reports, uncertain verdicts, test PR."""
        state: review.ReviewState = await guarded(review.review_state(app.repo, run_id))
        return state

    @api.post("/api/runs/{run_id}/plan/decision", dependencies=[Auth], tags=["review"])
    async def plan_decision(
        run_id: str, body: PlanDecision, app: AppDep, caller: CallerDep
    ) -> RunSummaryOut:
        person_only(caller)
        await guarded(
            review.decide_plan(
                app.repo,
                app.settings,
                run_id,
                body.decision,
                body.approver,
                plan=body.plan,
                reason=body.reason,
                approver_id=caller.key_id,
            )
        )
        await decided(app, caller, f"plan.{body.decision}d", f"run {run_id}", body.approver)
        return RunSummaryOut.of(await app.repo.get_run(run_id))

    @api.post("/api/runs/{run_id}/bugs/{bug_id}/decision", dependencies=[Auth], tags=["review"])
    async def bug_decision(
        run_id: str, bug_id: int, body: BugDecision, app: AppDep, caller: CallerDep
    ) -> RunSummaryOut:
        """Approve (optionally with an edited title/body) or reject a drafted bug report."""
        person_only(caller)
        await guarded(
            review.decide_bug(
                app.repo,
                app.settings,
                run_id,
                bug_id,
                body.decision,
                body.approver,
                title=body.title,
                body=body.body,
                reason=body.reason,
                approver_id=caller.key_id,
            )
        )
        await decided(
            app, caller, f"bug.{body.decision}d", f"run {run_id} report #{bug_id}", body.approver
        )
        return RunSummaryOut.of(await app.repo.get_run(run_id))

    @api.post("/api/runs/{run_id}/test-pr/decision", dependencies=[Auth], tags=["review"])
    async def pr_decision(
        run_id: str, body: Decided, app: AppDep, caller: CallerDep
    ) -> RunSummaryOut:
        person_only(caller)
        await guarded(
            review.decide_test_pr(
                app.repo,
                app.settings,
                run_id,
                body.decision,
                body.approver,
                body.reason,
                approver_id=caller.key_id,
            )
        )
        await decided(app, caller, f"test_pr.{body.decision}d", f"run {run_id}", body.approver)
        return RunSummaryOut.of(await app.repo.get_run(run_id))

    @api.post(
        "/api/runs/{run_id}/failures/{failure_id}/verdict", dependencies=[Auth], tags=["review"]
    )
    async def failure_verdict(
        run_id: str, failure_id: int, body: VerdictIn, app: AppDep, caller: CallerDep
    ) -> RunSummaryOut:
        """Decide a failure the Triage Analyst was not sure about."""
        person_only(caller)
        await guarded(
            review.resolve_failure(app.repo, run_id, failure_id, body.verdict, body.approver)
        )
        await decided(app, caller, "failure.decided", f"run {run_id} failure #{failure_id}",
                      body.approver)  # fmt: skip
        return RunSummaryOut.of(await app.repo.get_run(run_id))

    api.include_router(sandbox_routes.router)
    web_routes.install(api)
    return api
