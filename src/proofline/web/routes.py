"""The public landing page (/) and the review pages (/review) on the API.

Sign-in exchanges the API token for an HttpOnly, SameSite=Strict cookie; every
POST also checks that the Origin (or Referer) is this site, so another site
cannot submit decisions on a reviewer's behalf. Pages are served with a strict
Content-Security-Policy: no inline script or style, nothing from another origin.
"""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlparse

from fastapi import APIRouter, FastAPI, Form, HTTPException, Query, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from proofline import __version__
from proofline.agents.planner import TestPlan
from proofline.orchestrator.states import PARKED, TERMINAL, RunState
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
REVIEW = "/review"

_GOOD = {RunState.COMPLETED, RunState.PUBLISHED}
_BAD = {RunState.FAILED, RunState.STOPPED}


def usd(value: float | None) -> str:
    """One money format everywhere: $0.24, and <$0.01 for a fraction of a cent."""
    value = value or 0.0
    if 0 < value < 0.005:
        return "<$0.01"
    return f"${value:,.2f}"


def when(value: datetime | None) -> str:
    return value.strftime("%d %b %Y, %H:%M") if value else ""


def tone(state: str) -> str:
    """The status dot for a run state: waiting on a person, good, bad, running or done."""
    if state in PARKED:
        return "wait"
    if state in _GOOD:
        return "pass"
    if state in _BAD:
        return "fail"
    return "" if state in TERMINAL else "live"


def label(state: str) -> str:
    return state.replace("_", " ")


templates = Jinja2Templates(directory=str(_HERE / "templates"))
templates.env.globals["version"] = __version__
templates.env.filters.update(usd=usd, when=when, tone=tone, label=label)
templates.env.tests["match_png"] = lambda path: str(path).lower().endswith(".png")
router = APIRouter(prefix=REVIEW, include_in_schema=False)
site = APIRouter(include_in_schema=False)
static = StaticFiles(directory=_HERE / "static")

_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
    "form-action 'self'"
)
_HEADERS = {
    "Content-Security-Policy": _CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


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


def _safe_next(target: str | None) -> str:
    """Only a path inside the review pages, never another site (``//evil`` or ``/\\evil``)."""
    if not target or not target.startswith(REVIEW) or "\\" in target:
        return REVIEW
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc:
        return REVIEW
    return target


def _guard(request: Request, *, post: bool = False) -> str:
    if post:
        _same_origin(request)
    reviewer = _reviewer(request)
    if reviewer is None:
        here = request.url.path
        location = "/review/login"
        if here != REVIEW and not post:
            location += "?next=" + quote(here, safe="/")
        raise HTTPException(303, headers={"Location": location})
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


# -- public site -------------------------------------------------------------


@site.get("/", response_class=HTMLResponse)
async def landing(request: Request) -> Response:
    return templates.TemplateResponse(
        request, "landing.html", {"signed_in": _reviewer(request) is not None}
    )


@site.get("/robots.txt", response_class=PlainTextResponse)
async def robots() -> str:
    return "User-agent: *\nAllow: /$\nDisallow: /review\nDisallow: /api\n"


# -- sign in and out -----------------------------------------------------------


def _login_page(
    request: Request, *, next_url: str, name: str = "", status_code: int = 200, **extra: Any
) -> Response:
    return templates.TemplateResponse(
        request,
        "login.html",
        {"reviewer": None, "next": next_url, "name": name, **extra},
        status_code=status_code,
    )


@router.get("/login", response_class=HTMLResponse)
async def login_form(
    request: Request,
    next_url: Annotated[str | None, Query(alias="next")] = None,
    signed_out: bool = False,
) -> Response:
    target = _safe_next(next_url)
    if _reviewer(request) is not None:
        return RedirectResponse(target, status_code=303)
    return _login_page(
        request,
        next_url=target,
        name=request.cookies.get(NAME_COOKIE, "")[:60],
        message="You are signed out." if signed_out else None,
    )


@router.post("/login")
async def login(
    request: Request,
    name: Annotated[str, Form(max_length=60)],
    token: Annotated[str, Form(max_length=512)],
    next_url: Annotated[str | None, Form(alias="next")] = None,
) -> Response:
    _same_origin(request)
    target = _safe_next(next_url)
    expected = _app(request).settings.api_token
    if expected is None or not secrets.compare_digest(
        token.encode(), expected.get_secret_value().encode()
    ):
        return _login_page(
            request,
            next_url=target,
            name=name.strip(),
            error="That token does not match the API token of this deployment.",
            status_code=401,
        )
    response = RedirectResponse(target, status_code=303)
    secure = request.url.scheme == "https"
    for key, value in ((TOKEN_COOKIE, token), (NAME_COOKIE, name.strip()[:60])):
        response.set_cookie(key, value, httponly=True, samesite="strict", secure=secure)
    return response


@router.post("/logout")
async def logout(request: Request) -> Response:
    _same_origin(request)
    response = RedirectResponse("/review/login?signed_out=true", status_code=303)
    # The name stays, so the next sign-in on this browser is prefilled.
    response.delete_cookie(TOKEN_COOKIE, httponly=True, samesite="strict")
    return response


# -- review pages --------------------------------------------------------------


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
        review = await review_state(app.repo, run_id)
        current = next((b for b in review.bugs if b["id"] == bug_id), None)
        if current is None:
            return templates.TemplateResponse(
                request, "_alert.html", {"error": "No such bug report."}, status_code=409
            )
        if title is not None:
            current = {**current, "title": title, "body": body or current["body"]}
        return templates.TemplateResponse(
            request,
            "bug_card.html",
            {"bug": current, "run_id": run_id, "editable": True, "error": str(exc)},
            status_code=409,
        )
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


# -- errors and headers ----------------------------------------------------------

_ERRORS = {
    401: ("Sign in first", "This page needs a reviewer to be signed in."),
    403: ("Not allowed", "The request was refused. Forms only work from this site."),
    404: ("Page not found", "There is nothing at this address. The run may have been removed."),
    500: ("Something broke", "The server could not finish this request. It has been logged."),
}


def _wants_json(request: Request) -> bool:
    path = request.url.path
    return path.startswith("/api") or request.headers.get("hx-request") == "true"


def _error_page(request: Request, code: int) -> Response:
    title, text = _ERRORS.get(code, ("Request failed", "The request could not be completed."))
    return templates.TemplateResponse(
        request,
        "error.html",
        {"code": code, "title": title, "text": text, "reviewer": _reviewer(request)},
        status_code=code,
    )


def install(api: FastAPI) -> None:
    """Mount the site, the review pages, static files, HTML errors and security headers."""
    api.include_router(site)
    api.include_router(router)
    api.mount("/static", static, name="static")

    @api.exception_handler(StarletteHTTPException)
    async def html_errors(request: Request, exc: StarletteHTTPException) -> Response:
        if 300 <= exc.status_code < 400 and exc.headers and "Location" in exc.headers:
            return RedirectResponse(exc.headers["Location"], status_code=exc.status_code)
        if _wants_json(request):
            return await http_exception_handler(request, exc)
        return _error_page(request, exc.status_code)

    @api.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception) -> Response:
        if _wants_json(request):
            return JSONResponse({"detail": "Internal Server Error"}, status_code=500)
        return _error_page(request, 500)

    @api.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        path = request.url.path
        if not path.startswith(("/docs", "/redoc", "/openapi.json")):
            for key, value in _HEADERS.items():
                response.headers.setdefault(key, value)
        return response
