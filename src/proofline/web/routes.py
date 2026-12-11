"""The public landing page (/) and the review pages (/review) on the API.

Sign-in exchanges the API token for an HttpOnly, SameSite=Strict cookie; every
POST also checks that the Origin (or Referer) is this site, so another site
cannot submit decisions on a reviewer's behalf. Pages are served with a strict
Content-Security-Policy: no inline script or style, nothing from another origin.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, FastAPI, Form, HTTPException, Request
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

from proofline import __version__, audit, billing, demo, history, tenancy, usage
from proofline.agents.planner import TestPlan
from proofline.orchestrator.states import PARKED, TERMINAL, RunState
from proofline.projects import sample_target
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
from proofline.web import i18n, live, onboarding
from proofline.web.auth import Viewer, app_of, require, same_origin, secure_site, viewer
from proofline.web.auth import router as auth_router
from proofline.web.downloads import router as downloads_router
from proofline.web.settings import router as settings_router

if TYPE_CHECKING:
    from proofline.wiring import App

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


templates = Jinja2Templates(directory=str(_HERE / "templates"), context_processors=[i18n.context])
i18n.install(templates.env)
templates.env.globals["version"] = __version__
templates.env.filters.update(usd=usd, when=when, tone=tone, label=label, duration=live.duration)
templates.env.tests["match_png"] = lambda path: str(path).lower().endswith(".png")
NO_ARTIFACT = "no such artifact"

REPO = "https://github.com/Salma-Louhichi/Proofline"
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
    return app_of(request)


async def _page(request: Request, run_id: str, person: Viewer, **extra: Any) -> HTMLResponse:
    app = _app(request)
    try:
        run = await app.repo.get_run(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc
    review = await review_state(app.repo, run_id)
    plan = TestPlan.model_validate(run.plan) if run.plan else None
    progress = await live.live_state(app.repo, run)
    cov = await history.coverage(app.repo, run) if run.execution else None
    previous = await history.previous_run(app.repo, run) if cov else None
    before = await history.coverage(app.repo, previous) if previous else None
    known = [f for f in await app.repo.failures(run.id) if f.status == "known"]
    rejected_before = [
        f for f in await app.repo.failures(run.id) if f.decided_by == "earlier rejection"
    ]
    return templates.TemplateResponse(
        request,
        "run.html",
        {
            "run": run,
            "run_id": run.id,  # bug_card.html is also rendered alone, with only run_id
            "review": review,
            "plan": plan,
            "live": progress,
            "coverage": cov,
            "comparison": history.compare(before, cov) if before and cov else None,
            "previous": previous,
            "known": known,
            "rejected_before": rejected_before,
            "viewer": person,
            "reviewer": person.name,
            **extra,
        },
    )


# -- public site -------------------------------------------------------------


@site.get("/", response_class=HTMLResponse)
async def landing(request: Request) -> Response:
    return templates.TemplateResponse(
        request, "landing.html", {"signed_in": await viewer(request) is not None}
    )


@site.get("/guide", response_class=HTMLResponse)
async def guide(request: Request) -> Response:
    """How Proofline works, for a first-time user (signed in or not)."""
    person = await viewer(request)
    app = app_of(request)
    base = (app.settings.public_url or str(request.base_url)).rstrip("/")
    context = {
        "viewer": person,
        "reviewer": person.name if person else None,
        "section": "guide",
        "sample": sample_target(app.registry) is not None,
        "base_url": base,
        "progress": await onboarding.progress(app, person) if person and person.org else None,
        "start_hidden": request.cookies.get(onboarding.HIDE_COOKIE) == "hidden",
    }
    return templates.TemplateResponse(request, "guide.html", context)


@site.post("/billing/stripe/webhook", include_in_schema=False)
async def stripe_webhook(request: Request) -> Response:
    """Stripe tells Proofline about checkouts and subscriptions (signed, inbound)."""
    app = app_of(request)
    secret = app.settings.stripe_webhook_secret
    if secret is None:
        raise HTTPException(404, "billing is not configured")
    payload = await request.body()
    if len(payload) > 1_000_000:
        raise HTTPException(413, "too large")
    try:
        event = billing.verify(
            secret.get_secret_value(), payload, request.headers.get("stripe-signature", "")
        )
        done = await billing.handle(app.accounts, app.settings, event)
    except billing.BillingError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    return JSONResponse({"ok": True, "done": done})


async def _public(request: Request, template: str, page: str, **extra: Any) -> Response:
    app = app_of(request)
    context = {
        "signed_in": await viewer(request) is not None,
        "page": page,
        "region": app.settings.data_region,
        "repo": REPO,
        "base_url": (app.settings.public_url or str(request.base_url)).rstrip("/"),
        **extra,
    }
    return templates.TemplateResponse(request, template, context)


@site.get("/pricing", response_class=HTMLResponse)
async def pricing(request: Request) -> Response:
    return await _public(request, "pricing.html", "pricing", plans=usage.PLANS)


@site.get("/security", response_class=HTMLResponse)
async def security_page(request: Request) -> Response:
    return await _public(request, "security.html", "security")


@site.get("/documentation", response_class=HTMLResponse)
async def documentation(request: Request) -> Response:
    return await _public(request, "documentation.html", "docs")


@site.get("/demo", response_class=HTMLResponse)
async def demo_form(request: Request, plan: str | None = None) -> Response:
    chosen = plan if plan in usage.PLANS else None
    return await _public(request, "demo.html", "demo", value={}, plan=chosen)


@site.post("/demo", response_class=HTMLResponse)
async def demo_request(
    request: Request,
    name: Annotated[str, Form(max_length=120)],
    email: Annotated[str, Form(max_length=254)],
    company: Annotated[str, Form(max_length=120)],
    team_size: Annotated[str, Form(max_length=20)] = "",
    message: Annotated[str, Form(max_length=2000)] = "",
    website: Annotated[str, Form(max_length=200)] = "",
    plan: Annotated[str, Form(max_length=20)] = "",
) -> Response:
    """A demo request: stored, and emailed to the operator when mail is configured."""
    same_origin(request)
    value = {"name": name, "email": email, "company": company, "team_size": team_size,
             "message": message}  # fmt: skip
    if website.strip():  # a field people never see: a bot filled it in
        return await _public(request, "demo.html", "demo", sent=name.strip()[:60], value={})
    if not name.strip() or not company.strip() or "@" not in email or len(email) > 254:
        return await _public(request, "demo.html", "demo", value=value,
                             error="Give your name, a work email and your company.")  # fmt: skip
    if not demo.allow(request.client.host if request.client else "unknown"):
        busy = "Too many requests from here; try again in an hour."
        return await _public(request, "demo.html", "demo", value=value, error=busy)
    app = app_of(request)
    await demo.save(app, value | {"message": f"[plan: {plan}] {message}" if plan else message})
    return await _public(request, "demo.html", "demo", sent=name.strip()[:60], value={})


@site.get("/legal/dpa", response_class=HTMLResponse)
async def dpa(request: Request) -> Response:
    return await _public(request, "legal_dpa.html", "dpa")


@site.get("/robots.txt", response_class=PlainTextResponse)
async def robots() -> str:
    return "User-agent: *\nAllow: /$\nDisallow: /review\nDisallow: /api\n"


# -- review pages --------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
async def index(request: Request) -> Response:
    person = await require(request)
    repo = _app(request).repo
    waiting = await repo.waiting_runs()
    recent = [r for r in await repo.list_runs(50) if r.id not in {w.id for w in waiting}]
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "waiting": waiting,
            "runs": recent,
            "viewer": person,
            "reviewer": person.name,
            "section": "reviews",
            "progress": await onboarding.progress(_app(request), person),
            "show_start": request.cookies.get(onboarding.HIDE_COOKIE) != "hidden",
        },
    )


@router.get("/{run_id}", response_class=HTMLResponse)
async def run_page(request: Request, run_id: str) -> Response:
    return await _page(request, run_id, await require(request))


@router.get("/{run_id}/live")
async def run_live(request: Request, run_id: str) -> dict[str, Any]:
    """Small and cheap, for the run page to poll: it redraws only when this changes."""
    await require(request)
    try:
        run = await _app(request).repo.get_run(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc
    state = await live.live_state(_app(request).repo, run)
    return {
        "state": state.state,
        "label": run.state,
        "running": state.running,
        "parked": state.parked,
        "finished": state.finished,
        "headline": state.headline,
        "signature": state.signature,
    }


async def _audit(app: App, person: Viewer, action: str, target: str, **detail: object) -> None:
    if person.org is not None:
        await audit.record(app.repo, person.org.id, audit.actor_of(person), action, target,
                           **detail)  # fmt: skip


@router.post("/{run_id}/cancel", response_class=HTMLResponse)
async def cancel_run(request: Request, run_id: str) -> Response:
    """Stop a run: at once when no worker is on it, else at its next step."""
    person = await require(request, "review", post=True)
    app = _app(request)
    try:
        run = await app.repo.request_cancel(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc
    await _audit(app, person, "run.cancelled", f"run {run_id}")
    done = run.state == "cancelled"
    message = "Run cancelled." if done else "Cancelling: the run stops at the end of this step."
    return await _page(request, run_id, person, message=message)


@router.post("/{run_id}/plan", response_class=HTMLResponse)
async def plan_decision(
    request: Request,
    run_id: str,
    decision: Annotated[Decision, Form()],
    reason: Annotated[str | None, Form()] = None,
) -> Response:
    person = await require(request, "review", post=True)
    app = _app(request)
    try:
        await decide_plan(
            app.repo,
            app.settings,
            run_id,
            decision,
            person.name,
            reason=reason,
            approver_id=person.approver_id,
        )
    except ReviewError as exc:
        return await _page(request, run_id, person, error=str(exc))
    await _audit(app, person, f"plan.{decision}d", f"run {run_id}", reason=reason)
    return await _page(request, run_id, person, message=f"Plan {decision}d.")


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
    person = await require(request, "review", post=True)
    app = _app(request)
    try:
        await decide_bug(
            app.repo,
            app.settings,
            run_id,
            bug_id,
            decision,
            person.name,
            title=title,
            body=body,
            reason=reason,
            approver_id=person.approver_id,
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
    await _audit(app, person, f"bug.{decision}d", f"run {run_id} report #{bug_id}",
                 title=bug["title"], reason=reason)  # fmt: skip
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
    person = await require(request, "review", post=True)
    app = _app(request)
    try:
        await decide_test_pr(
            app.repo,
            app.settings,
            run_id,
            decision,
            person.name,
            reason,
            approver_id=person.approver_id,
        )
    except ReviewError as exc:
        return await _page(request, run_id, person, error=str(exc))
    await _audit(app, person, f"test_pr.{decision}d", f"run {run_id}", reason=reason)
    return await _page(request, run_id, person, message=f"Test pull request {decision}d.")


@router.post("/{run_id}/failures/{failure_id}", response_class=HTMLResponse)
async def failure_verdict(
    request: Request, run_id: str, failure_id: int, verdict: Annotated[HumanVerdict, Form()]
) -> Response:
    person = await require(request, "review", post=True)
    app = _app(request)
    try:
        await resolve_failure(app.repo, run_id, failure_id, verdict, person.name)
    except ReviewError as exc:
        return await _page(request, run_id, person, error=str(exc))
    await _audit(app, person, "failure.decided", f"run {run_id} failure #{failure_id}",
                 verdict=verdict)  # fmt: skip
    return await _page(request, run_id, person, message=f"Recorded: {verdict}.")


@router.get("/{run_id}/files/{path:path}", response_class=HTMLResponse)
async def test_file(request: Request, run_id: str, path: str) -> Response:
    person = await require(request)
    files = await _app(request).repo.test_files(run_id)  # empty for another org's run
    if path not in files:
        raise HTTPException(404, "no such test file")
    return templates.TemplateResponse(
        request,
        "file.html",
        {
            "run_id": run_id,
            "path": path,
            "content": files[path],
            "viewer": person,
            "reviewer": person.name,
        },
    )


@router.get("/{run_id}/artifact")
async def artifact(request: Request, run_id: str, path: str) -> Response:
    """Screenshots only, from inside this run's artifacts folder, for its own organization."""
    await require(request)
    try:
        await _app(request).repo.get_run(run_id)  # scoped: another org's run is not found
    except RunNotFoundError as exc:
        raise HTTPException(404, NO_ARTIFACT) from exc
    run_dir = (_app(request).engine.runs_dir / run_id).resolve()
    target = (run_dir / path).resolve()
    if not target.is_relative_to(run_dir / "artifacts") or target.suffix != ".png":
        raise HTTPException(404, NO_ARTIFACT)
    if not target.is_file():
        raise HTTPException(404, NO_ARTIFACT)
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


async def _name(request: Request) -> str | None:
    person = await viewer(request)
    return person.name if person else None


async def _error_page(request: Request, code: int) -> Response:
    title, text = _ERRORS.get(code, ("Request failed", "The request could not be completed."))
    return templates.TemplateResponse(
        request,
        "error.html",
        {"code": code, "title": title, "text": text, "reviewer": await _name(request)},
        status_code=code,
    )


def install(api: FastAPI) -> None:
    """Mount the site, the review pages, static files, HTML errors and security headers."""
    api.include_router(site)
    api.include_router(auth_router)
    api.include_router(settings_router)
    api.include_router(downloads_router)
    api.include_router(router)
    api.mount("/static", static, name="static")

    @api.exception_handler(StarletteHTTPException)
    async def html_errors(request: Request, exc: StarletteHTTPException) -> Response:
        if 300 <= exc.status_code < 400 and exc.headers and "Location" in exc.headers:
            return RedirectResponse(exc.headers["Location"], status_code=exc.status_code)
        if _wants_json(request):
            return await http_exception_handler(request, exc)
        return await _error_page(request, exc.status_code)

    @api.exception_handler(RunNotFoundError)
    async def run_not_found(request: Request, exc: RunNotFoundError) -> Response:
        """Another organization's run is indistinguishable from one that does not exist."""
        if _wants_json(request):
            return JSONResponse({"detail": "run not found"}, status_code=404)
        return await _error_page(request, 404)

    @api.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception) -> Response:
        if _wants_json(request):
            return JSONResponse({"detail": "Internal Server Error"}, status_code=500)
        return await _error_page(request, 500)

    @api.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Fail closed: a request sees no organization's data until it is authenticated
        # (auth.require for pages, the API key dependency for /api).
        with tenancy.acting_for(tenancy.DENIED):
            response = await call_next(request)
        path = request.url.path
        if not path.startswith(("/docs", "/redoc", "/openapi.json")):
            for key, value in _HEADERS.items():
                response.headers.setdefault(key, value)
        i18n.finish(request, response, secure=secure_site(request))
        return response
