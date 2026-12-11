"""Who is calling: browser sessions, sign-in (OpenID Connect or the API token),
organizations and roles.

A browser session is a random id in an HttpOnly cookie; the database keeps its
hash, the user and the organization being worked in. Every page that needs a
person calls ``require``, which also sets the tenancy scope for the request, so
nothing the page reads or writes can belong to another organization.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import quote, urlparse

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from proofline import audit, tenancy
from proofline.storage.accounts import AccountError, can_manage, can_review, slugify
from proofline.storage.models import Membership
from proofline.web.oidc import LoginState, SignInError, seal, unseal

if TYPE_CHECKING:
    from proofline.storage.models import Organization, User
    from proofline.wiring import App

SESSION_COOKIE = "proofline_session"
LOGIN_COOKIE = "proofline_login"
NAME_COOKIE = "proofline_reviewer"  # prefills the token sign-in form; not a credential
TOKEN_ISSUER = "proofline:api-token"  # noqa: S105  # an issuer name, not a secret
REVIEW = "/review"
LOGIN = "/review/login"

router = APIRouter(include_in_schema=False)
_PROCESS_SECRET = secrets.token_urlsafe(32)  # if PROOFLINE_SESSION_SECRET is unset

Need = Literal["view", "review", "manage"]


@dataclass
class Viewer:
    user: User
    session: str
    org: Organization | None = None
    role: str | None = None
    orgs: list[tuple[Organization, str]] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.user.name

    @property
    def can_review(self) -> bool:
        return can_review(self.role)

    @property
    def can_manage(self) -> bool:
        return can_manage(self.role)

    @property
    def approver_id(self) -> str:
        return self.user.id


def app_of(request: Request) -> App:
    state: App = request.app.state.proofline
    return state


def same_origin(request: Request) -> None:
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source or urlparse(source).netloc != request.url.netloc:
        raise HTTPException(403, "cross-site request refused")


def safe_next(target: str | None, default: str = REVIEW) -> str:
    """Only a path on this site's app pages, never another site (``//evil``, ``/\\evil``)."""
    if not target or "\\" in target or not target.startswith((REVIEW, "/settings")):
        return default
    parsed = urlparse(target)
    return default if parsed.scheme or parsed.netloc else target


def secure_site(request: Request) -> bool:
    public = app_of(request).settings.public_url
    return (public or str(request.base_url)).startswith("https")


def _set_session(request: Request, response: Response, secret: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        secret,
        httponly=True,
        samesite="lax",  # sent on the redirect back from the identity provider
        secure=secure_site(request),
        max_age=12 * 3600,
    )


async def viewer(request: Request) -> Viewer | None:
    """The signed-in person, with their current organization; None if signed out."""
    if hasattr(request.state, "viewer"):
        cached: Viewer | None = request.state.viewer
        return cached
    accounts = app_of(request).accounts
    secret = request.cookies.get(SESSION_COOKIE, "")
    found: Viewer | None = None
    with tenancy.system():
        resolved = await accounts.resolve_session(secret)
        if resolved is not None:
            user, session = resolved
            orgs = await accounts.orgs_of(user.id)
            current = next((o for o in orgs if o[0].id == session.org_id), None)
            current = current or (orgs[0] if orgs else None)
            found = Viewer(user=user, session=secret, orgs=orgs)
            if current is not None:
                found.org, found.role = current
    if found is not None and found.org is not None:
        tenancy.enter(found.org.id)
    request.state.viewer = found
    return found


async def require(request: Request, need: Need = "view", *, post: bool = False) -> Viewer:
    if post:
        same_origin(request)
    person = await viewer(request)
    if person is None:
        here = request.url.path
        location = LOGIN
        if here != REVIEW and not post:
            location += "?next=" + quote(here, safe="/")
        raise HTTPException(303, headers={"Location": location})
    if person.org is None:
        raise HTTPException(303, headers={"Location": "/onboarding"})
    if (need == "review" and not person.can_review) or (need == "manage" and not person.can_manage):
        raise HTTPException(403, f"your role ({person.role}) cannot do this")
    return person


async def _signed_in(request: Request, user: User, next_url: str) -> Response:
    """Create the session in the user's first organization (or send them to onboarding)."""
    accounts = app_of(request).accounts
    with tenancy.system():
        orgs = await accounts.orgs_of(user.id)
        secret = await accounts.create_session(user.id, orgs[0][0].id if orgs else None)
    if orgs:
        await audit.record(app_of(request).repo, orgs[0][0].id, f"{user.name} <{user.email}>",
                           "signed_in", user.email, via=user.issuer)  # fmt: skip
    response = RedirectResponse(next_url if orgs else "/onboarding", status_code=303)
    _set_session(request, response, secret)
    response.delete_cookie(LOGIN_COOKIE, path="/auth")
    return response


# -- pages ------------------------------------------------------------------------


def login_page(request: Request, *, status_code: int = 200, **extra: Any) -> Response:
    from proofline.web.routes import templates  # the shared Jinja environment

    app = app_of(request)
    context = {
        "reviewer": None,
        "oidc": app.oidc is not None,
        "provider": app.settings.oidc_provider_name,
        "token_sign_in": app.settings.token_sign_in and app.settings.api_token is not None,
        "name": request.cookies.get(NAME_COOKIE, "")[:60],
        **extra,
    }
    return templates.TemplateResponse(request, "login.html", context, status_code=status_code)


@router.get("/review/login", response_class=HTMLResponse)
async def login_form(
    request: Request,
    next_url: Annotated[str | None, Query(alias="next")] = None,
    signed_out: bool = False,
    error: str | None = None,
) -> Response:
    target = safe_next(next_url)
    person = await viewer(request)
    if person is not None and person.org is not None:
        return RedirectResponse(target, status_code=303)
    return login_page(
        request,
        next=target,
        message="You are signed out." if signed_out else None,
        error=error,
    )


@router.post("/review/login")
async def token_login(
    request: Request,
    name: Annotated[str, Form(max_length=60)],
    token: Annotated[str, Form(max_length=512)],
    next_url: Annotated[str | None, Form(alias="next")] = None,
) -> Response:
    """Local sign-in with the API token: an owner of the default organization."""
    same_origin(request)
    app = app_of(request)
    target = safe_next(next_url)
    expected = app.settings.api_token
    if not app.settings.token_sign_in or expected is None:
        raise HTTPException(404, "token sign-in is turned off")
    if not secrets.compare_digest(token.encode(), expected.get_secret_value().encode()):
        return login_page(
            request,
            next=target,
            name=name.strip(),
            error="That token does not match the API token of this deployment.",
            status_code=401,
        )
    display = name.strip()[:60] or "reviewer"
    with tenancy.system():
        user = await app.accounts.upsert_user(
            issuer=TOKEN_ISSUER,
            subject=slugify(display, max_length=60),
            email=f"{slugify(display, max_length=60)}@token.local",
            name=display,
        )
        async with app.repo.session() as s:
            if await s.get(Membership, (tenancy.DEFAULT_ORG, user.id)) is None:
                s.add(Membership(org_id=tenancy.DEFAULT_ORG, user_id=user.id, role="owner"))
    response = await _signed_in(request, user, target)
    response.set_cookie(NAME_COOKIE, display, httponly=True, samesite="strict",
                        secure=secure_site(request))  # fmt: skip
    return response


def _redirect_uri(request: Request) -> str:
    base = app_of(request).settings.public_url or str(request.base_url)
    return base.rstrip("/") + "/auth/callback"


def _state_secret(request: Request) -> str:
    configured = app_of(request).settings.session_secret
    return configured.get_secret_value() if configured else _PROCESS_SECRET


@router.get("/auth/start")
async def oidc_start(
    request: Request, next_url: Annotated[str | None, Query(alias="next")] = None
) -> Response:
    oidc = app_of(request).oidc
    if oidc is None:
        raise HTTPException(404, "single sign-on is not configured")
    login = oidc.new_login(safe_next(next_url))
    try:
        location = await oidc.authorize_url(login, _redirect_uri(request))
    except SignInError as exc:
        return login_page(
            request, next=login.next, error=f"Sign-in is unavailable: {exc}.", status_code=503
        )
    response = RedirectResponse(location, 303)
    secure = secure_site(request)
    response.set_cookie(
        LOGIN_COOKIE,
        seal(_state_secret(request), login.__dict__),
        httponly=True,
        # The provider posts the ID token back from its own site (form_post); a lax
        # cookie would not come with that POST. "none" needs https, and the cookie
        # is still bound to this sign-in by the state and nonce it carries.
        samesite="none" if oidc.form_post and secure else "lax",
        secure=secure,
        max_age=600,
        path="/auth",
    )
    return response


@router.get("/auth/callback")
async def oidc_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    """Authorization code flow: the provider redirects back with a code."""
    return await _callback(request, state=state, error=error, code=code)


@router.post("/auth/callback")
async def oidc_form_post(
    request: Request,
    id_token: Annotated[str | None, Form(max_length=16_384)] = None,
    state: Annotated[str | None, Form(max_length=512)] = None,
    error: Annotated[str | None, Form(max_length=512)] = None,
) -> Response:
    """Pinned-metadata flow: the provider posts the ID token back from its own site,
    so there is no same-origin check; the state and nonce bind it to this browser."""
    return await _callback(request, state=state, error=error, id_token=id_token)


async def _callback(
    request: Request,
    *,
    state: str | None,
    error: str | None,
    code: str | None = None,
    id_token: str | None = None,
) -> Response:
    app = app_of(request)
    oidc = app.oidc
    if oidc is None or (id_token is not None and not oidc.form_post):
        raise HTTPException(404, "single sign-on is not configured")
    try:
        if error:
            raise SignInError(f"the provider said: {error}")
        saved = unseal(_state_secret(request), request.cookies.get(LOGIN_COOKIE, ""))
        login = LoginState(**{k: saved[k] for k in ("state", "nonce", "verifier", "next")})
        if not state or not secrets.compare_digest(state, login.state):
            raise SignInError("the sign-in response does not match this browser")
        if oidc.form_post:
            if not id_token:
                raise SignInError("the provider sent no ID token")
            identity = await oidc.finish_id_token(id_token=id_token, login=login)
        else:
            if not code:
                raise SignInError("the provider sent no code")
            identity = await oidc.finish(
                code=code, login=login, redirect_uri=_redirect_uri(request)
            )
    except SignInError as exc:
        return login_page(request, next=REVIEW, error=f"Sign-in failed: {exc}.", status_code=400)
    with tenancy.system():
        user = await app.accounts.upsert_user(
            issuer=identity.issuer,
            subject=identity.subject,
            email=identity.email,
            name=identity.name,
        )
        if identity.email_verified:
            await app.accounts.accept_invitations(user)
    return await _signed_in(request, user, safe_next(login.next))


@router.post("/review/logout")
async def logout(request: Request) -> Response:
    same_origin(request)
    secret = request.cookies.get(SESSION_COOKIE, "")
    if secret:
        with tenancy.system():
            await app_of(request).accounts.end_session(secret)
    response = RedirectResponse(f"{LOGIN}?signed_out=true", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


# -- organizations -------------------------------------------------------------------


@router.get("/onboarding", response_class=HTMLResponse)
async def onboarding(request: Request) -> Response:
    from proofline.web.routes import templates

    person = await viewer(request)
    if person is None:
        return RedirectResponse(LOGIN, status_code=303)
    return templates.TemplateResponse(
        request, "onboarding.html", {"viewer": person, "reviewer": person.name}
    )


@router.post("/onboarding")
async def create_org(request: Request, name: Annotated[str, Form(max_length=80)]) -> Response:
    from proofline.web.routes import templates

    same_origin(request)
    person = await viewer(request)
    if person is None:
        return RedirectResponse(LOGIN, status_code=303)
    accounts = app_of(request).accounts
    try:
        with tenancy.system():
            org = await accounts.create_org(name, person.user.id)
            await accounts.switch_org(person.session, org.id)
    except AccountError as exc:
        return templates.TemplateResponse(
            request,
            "onboarding.html",
            {"viewer": person, "reviewer": person.name, "error": str(exc), "value": name},
            status_code=400,
        )
    await audit.record(accounts.repo, org.id, audit.actor_of(person), "organization.created",
                       org.name)  # fmt: skip
    return RedirectResponse("/settings/projects/new?welcome=1", status_code=303)


@router.post("/orgs/switch")
async def switch_org(request: Request, org_id: Annotated[str, Form(max_length=32)]) -> Response:
    same_origin(request)
    person = await viewer(request)
    if person is None:
        return RedirectResponse(LOGIN, status_code=303)
    if org_id not in {org.id for org, _ in person.orgs}:
        raise HTTPException(403, "you are not a member of that organization")
    with tenancy.system():
        await app_of(request).accounts.switch_org(person.session, org_id)
    return RedirectResponse(REVIEW, status_code=303)
