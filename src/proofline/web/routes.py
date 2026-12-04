"""Review pages. Mounted under /review on the API.

Sign-in exchanges the API token for an HttpOnly, SameSite=Strict cookie; every
POST also checks that the Origin (or Referer) is this site, so another site
cannot submit decisions on a reviewer's behalf.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from proofline.agents.planner import TestPlan
from proofline.review import (
    Decision,
    HumanVerdict,
    ReviewError,
    decide_bug,
    decide_plan,
    decide_test_pr,
    resolve_failure,
    review_state,
)
from proofline.storage.repo import RunNotFoundError
from proofline.wiring import App

TOKEN_COOKIE = "proofline_review"  # noqa: S105 (cookie name, not a secret)
NAME_COOKIE = "proofline_reviewer"
_HERE = Path(__file__).parent

templates = Jinja2Templates(directory=str(_HERE / "templates"))
router = APIRouter(prefix="/review", include_in_schema=False)
static = StaticFiles(directory=_HERE / "static")


def _app(request: Request) -> App:
    state: App = request.app.state.proofline
    return state


def _reviewer(request: Request) -> str | None:
    """The reviewer's name if the cookie holds the valid API token, else None."""
    expected = _app(request).settings.api_token
    token = request.cookies.get(TOKEN_COOKIE, "")
    if expected is None or not secrets.compare_digest(
        token.encode(), expected.get_secret_value().encode()
    ):
        return None
    return request.cookies.get(NAME_COOKIE, "reviewer")[:60] or "reviewer"


def _same_origin(request: Request) -> None:
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source or urlparse(source).netloc != request.url.netloc:
        raise HTTPException(403, "cross-site request refused")


def _guard(request: Request, *, post: bool = False) -> str:
    if post:
        _same_origin(request)
    reviewer = _reviewer(request)
    if reviewer is None:
        raise HTTPException(303, headers={"Location": "/review/login"})
    return reviewer


async def _page(request: Request, run_id: str, reviewer: str, **extra: Any) -> HTMLResponse:
    app = _app(request)
    try:
        run = await app.repo.get_run(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc
    review = await review_state(app.repo, run_id)
    plan = TestPlan.model_validate(run.plan) if run.plan else None
    return templates.TemplateResponse(
        request,
        "run.html",
        {
            "run": run,
            "run_id": run.id,  # bug_card.html is also rendered alone, with only run_id
            "review": review,
            "plan": plan,
            "reviewer": reviewer,
            **extra,
        },
    )


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request) -> Response:
    return templates.TemplateResponse(request, "login.html", {"reviewer": None})


@router.post("/login")
async def login(
    request: Request, name: Annotated[str, Form()], token: Annotated[str, Form()]
) -> Response:
    _same_origin(request)
    expected = _app(request).settings.api_token
    if expected is None or not secrets.compare_digest(
        token.encode(), expected.get_secret_value().encode()
    ):
        return templates.TemplateResponse(
            request, "login.html", {"reviewer": None, "error": "Wrong token."}, status_code=401
        )
    response = RedirectResponse("/review", status_code=303)
    secure = request.url.scheme == "https"
    for key, value in ((TOKEN_COOKIE, token), (NAME_COOKIE, name.strip()[:60])):
        response.set_cookie(key, value, httponly=True, samesite="strict", secure=secure)
    return response


@router.get("", response_class=HTMLResponse)
async def index(request: Request) -> Response:
    reviewer = _guard(request)
    repo = _app(request).repo
    waiting = await repo.waiting_runs()
    recent = [r for r in await repo.list_runs(50) if r.id not in {w.id for w in waiting}]
    return templates.TemplateResponse(
        request, "index.html", {"waiting": waiting, "runs": recent, "reviewer": reviewer}
    )


@router.get("/{run_id}", response_class=HTMLResponse)
async def run_page(request: Request, run_id: str) -> Response:
    return await _page(request, run_id, _guard(request))


@router.post("/{run_id}/plan", response_class=HTMLResponse)
async def plan_decision(
    request: Request,
    run_id: str,
    decision: Annotated[Decision, Form()],
    reason: Annotated[str | None, Form()] = None,
) -> Response:
    reviewer = _guard(request, post=True)
    app = _app(request)
    try:
        await decide_plan(app.repo, app.settings, run_id, decision, reviewer, reason=reason)
    except ReviewError as exc:
        return await _page(request, run_id, reviewer, error=str(exc))
    return await _page(request, run_id, reviewer, message=f"Plan {decision}d.")


@router.post("/{run_id}/bugs/{bug_id}", response_class=HTMLResponse)
async def bug_decision(
    request: Request,
    run_id: str,
    bug_id: int,
    decision: Annotated[Decision, Form()],
    title: Annotated[str | None, Form()] = None,
    body: Annotated[str | None, Form()] = None,
    reason: Annotated[str | None, Form()] = None,
) -> Response:
    reviewer = _guard(request, post=True)
    app = _app(request)
    try:
        await decide_bug(
            app.repo,
            app.settings,
            run_id,
            bug_id,
            decision,
            reviewer,
            title=title,
            body=body,
            reason=reason,
        )
    except (ReviewError, KeyError) as exc:
        return HTMLResponse(f'<p class="error" role="alert">{exc}</p>', status_code=409)
    review = await review_state(app.repo, run_id)
    bug = next(b for b in review.bugs if b["id"] == bug_id)
    return templates.TemplateResponse(
        request, "bug_card.html", {"bug": bug, "run_id": run_id, "editable": False}
    )


@router.post("/{run_id}/test-pr", response_class=HTMLResponse)
async def pr_decision(
    request: Request,
    run_id: str,
    decision: Annotated[Decision, Form()],
    reason: Annotated[str | None, Form()] = None,
) -> Response:
    reviewer = _guard(request, post=True)
    app = _app(request)
    try:
        await decide_test_pr(app.repo, app.settings, run_id, decision, reviewer, reason)
    except ReviewError as exc:
        return await _page(request, run_id, reviewer, error=str(exc))
    return await _page(request, run_id, reviewer, message=f"Test pull request {decision}d.")


@router.post("/{run_id}/failures/{failure_id}", response_class=HTMLResponse)
async def failure_verdict(
    request: Request, run_id: str, failure_id: int, verdict: Annotated[HumanVerdict, Form()]
) -> Response:
    reviewer = _guard(request, post=True)
    app = _app(request)
    try:
        await resolve_failure(app.repo, run_id, failure_id, verdict, reviewer)
    except ReviewError as exc:
        return await _page(request, run_id, reviewer, error=str(exc))
    return await _page(request, run_id, reviewer, message=f"Recorded: {verdict}.")


@router.get("/{run_id}/files/{path:path}", response_class=HTMLResponse)
async def test_file(request: Request, run_id: str, path: str) -> Response:
    reviewer = _guard(request)
    files = await _app(request).repo.test_files(run_id)
    if path not in files:
        raise HTTPException(404, "no such test file")
    return templates.TemplateResponse(
        request,
        "file.html",
        {"run_id": run_id, "path": path, "content": files[path], "reviewer": reviewer},
    )


@router.get("/{run_id}/artifact")
async def artifact(request: Request, run_id: str, path: str) -> Response:
    """Screenshots only, and only from inside this run's artifacts folder."""
    _guard(request)
    run_dir = (_app(request).engine.runs_dir / run_id).resolve()
    target = (run_dir / path).resolve()
    if not target.is_relative_to(run_dir / "artifacts") or target.suffix != ".png":
        raise HTTPException(404, "no such artifact")
    if not target.is_file():
        raise HTTPException(404, "no such artifact")
    return FileResponse(target, media_type="image/png")
