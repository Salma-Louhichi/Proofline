"""Organization settings: projects (and their domain verification), members and
invitations, API keys."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from proofline import (
    audit,
    billing,
    demo,
    domains,
    importers,
    mailer,
    notify,
    projects,
    retention,
    scheduling,
    tenancy,
    usage,
)
from proofline.guardrails import PolicyViolation
from proofline.guardrails.targets import TrackerConfig
from proofline.llm.pricing import UnknownModelPriceError
from proofline.orchestrator.runconfig import RunOptions
from proofline.sealing import SealingError, seal, unseal
from proofline.storage.accounts import ASSIGNABLE, ROLES, AccountError, Role, slugify
from proofline.storage.models import Project, utcnow
from proofline.web import dashboard
from proofline.web.auth import Viewer, app_of, require

if TYPE_CHECKING:
    from proofline.wiring import App

router = APIRouter(prefix="/settings", include_in_schema=False)


def render(
    request: Request, name: str, person: Viewer, status_code: int = 200, **extra: Any
) -> Response:
    from proofline.web.routes import templates

    context = {"viewer": person, "reviewer": person.name, "roles": ASSIGNABLE, **extra}
    return templates.TemplateResponse(request, name, context, status_code=status_code)


@router.get("", include_in_schema=False)
async def settings_home() -> Response:
    return RedirectResponse("/settings/projects", status_code=303)


async def _audit(
    request: Request, person: Viewer, action: str, target: str, **detail: object
) -> None:
    if person.org is not None:
        await audit.record(app_of(request).repo, person.org.id, audit.actor_of(person), action,
                           target, **detail)  # fmt: skip


# -- members -----------------------------------------------------------------------


async def _members_page(
    request: Request, person: Viewer, status_code: int = 200, **extra: Any
) -> Response:
    accounts = app_of(request).accounts
    assert person.org is not None
    invitations = await accounts.invitations(person.org.id)
    return render(
        request,
        "settings_members.html",
        person,
        status_code=status_code,
        section="settings",
        tab="members",
        members=await accounts.members(person.org.id),
        invitations=[(i, _letter(request, person, i.email, i.role)) for i in invitations],
        emails_sent=mailer.configured(app_of(request).settings),
        **extra,
    )


@router.get("/members", response_class=HTMLResponse)
async def members(request: Request) -> Response:
    return await _members_page(request, await require(request, "manage"))


@router.post("/members/invite", response_class=HTMLResponse)
async def invite(
    request: Request,
    email: Annotated[str, Form(max_length=254)],
    role: Annotated[Role, Form()],
) -> Response:
    person = await require(request, "manage", post=True)
    assert person.org is not None
    app = app_of(request)
    try:
        invitation = await app.accounts.invite(person.org.id, email, role, person.user.id)
    except AccountError as exc:
        return await _members_page(request, person, 400, error=str(exc))
    letter = _letter(request, person, invitation.email, invitation.role)
    await _audit(request, person, "member.invited", invitation.email, role=invitation.role)
    if mailer.configured(app.settings):
        try:
            await mailer.send_invite(app.settings, letter)
        except mailer.MailError as exc:
            return await _members_page(
                request,
                person,
                error=f"The invitation is saved, but the email could not be sent ({exc}). "
                "Send it yourself below.",
                letter=letter,
            )
        return await _members_page(
            request,
            person,
            message=f"Invitation emailed to {letter.to}. They join as {letter.role} when they "
            "sign in with that address.",
        )
    return await _members_page(
        request,
        person,
        message=f"Invitation saved for {letter.to}. Send them the email below.",
        letter=letter,
    )


def _letter(request: Request, person: Viewer, email: str, role: str) -> mailer.Invite:
    assert person.org is not None
    base = (app_of(request).settings.public_url or str(request.base_url)).rstrip("/")
    return mailer.Invite(
        to=email,
        org=person.org.name,
        role=role,
        inviter=person.name,
        sign_in_url=f"{base}/review/login",
    )


@router.post("/members/{user_id}", response_class=HTMLResponse)
async def change_member(
    request: Request,
    user_id: str,
    role: Annotated[str, Form(max_length=12)],
) -> Response:
    """Change a member's role, or remove them (role 'remove')."""
    person = await require(request, "manage", post=True)
    assert person.org is not None
    accounts = app_of(request).accounts
    current = await accounts.role(person.org.id, user_id)
    if current is None:
        raise HTTPException(404, "no such member")
    if user_id == person.user.id:
        raise HTTPException(403, "you cannot change your own role")
    new_role: Role | None = None if role == "remove" else _role(role)
    try:
        await accounts.set_role(person.org.id, user_id, new_role)
    except AccountError as exc:
        return await _members_page(request, person, 400, error=str(exc))
    member = await accounts.get_user(user_id)
    await _audit(request, person, "member.removed" if new_role is None else "member.role_changed",
                 member.email if member else user_id, before=current, after=new_role)  # fmt: skip
    if user_id == person.user.id and new_role is None:
        return RedirectResponse("/review", status_code=303)
    return await _members_page(request, person, message="Member updated.")


def _role(value: str) -> Role:
    for role in ROLES:
        if role == value:
            return role
    raise HTTPException(422, "unknown role")


@router.post("/invitations/{invitation_id}/revoke", response_class=HTMLResponse)
async def revoke_invitation(request: Request, invitation_id: int) -> Response:
    person = await require(request, "manage", post=True)
    assert person.org is not None
    await app_of(request).accounts.revoke_invitation(person.org.id, invitation_id)
    await _audit(request, person, "member.invitation_withdrawn", f"invitation #{invitation_id}")
    return await _members_page(request, person, message="Invitation withdrawn.")


# -- demo requests, for the operator ---------------------------------------------------


@router.get("/demo-requests", response_class=HTMLResponse)
async def demo_requests(request: Request) -> Response:
    """The public site's demo requests. Only the operator's own (default) organization:
    these people wrote to whoever runs this deployment, not to a customer."""
    person = await require(request, "manage")
    if person.org is None or person.org.id != tenancy.DEFAULT_ORG:
        raise HTTPException(404, "not found")
    return render(
        request, "settings_demo.html", person, section="settings", tab="demo",
        items=await demo.latest(app_of(request)),
    )  # fmt: skip


# -- audit log ------------------------------------------------------------------------


def _day(value: str | None, *, end: bool = False) -> datetime | None:
    """A YYYY-MM-DD from the filter form, as the start (or the end) of that UTC day."""
    if not value:
        return None
    try:
        day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError as exc:
        raise HTTPException(422, "dates are YYYY-MM-DD") from exc
    return day + timedelta(days=1) if end else day


@router.get("/audit", response_class=HTMLResponse)
async def audit_page(
    request: Request,
    action: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> Response:
    """Who did what, and when: the latest 200 entries, filtered."""
    person = await require(request, "manage")
    assert person.org is not None
    events = await audit.entries(
        app_of(request).repo, person.org.id, since=_day(since), until=_day(until, end=True),
        action=(action or "").strip() or None, limit=200,
    )  # fmt: skip
    query = urlencode({k: v for k, v in {"action": action, "since": since,
                                         "until": until}.items() if v})  # fmt: skip
    return render(
        request, "settings_audit.html", person, section="settings", tab="audit", events=events,
        filters={"action": action or "", "since": since or "", "until": until or ""},
        query=query,
    )  # fmt: skip


@router.get("/audit/export")
async def audit_export(
    request: Request,
    format: str = "csv",
    action: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> Response:
    """The whole log for the range, as CSV or JSON, for compliance and archives."""
    person = await require(request, "manage")
    assert person.org is not None
    if format not in ("csv", "json"):
        raise HTTPException(422, "format is csv or json")
    events = await audit.entries(
        app_of(request).repo, person.org.id, since=_day(since), until=_day(until, end=True),
        action=(action or "").strip() or None,
    )  # fmt: skip
    await _audit(request, person, "audit.exported", format, entries=len(events))
    stamp = utcnow().strftime("%Y%m%d")
    name = f"proofline-audit-{person.org.slug}-{stamp}.{format}"
    body = audit.to_csv(events) if format == "csv" else audit.to_json(events)
    media = "text/csv; charset=utf-8" if format == "csv" else "application/json"
    return Response(body, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})  # fmt: skip


# -- data: retention, location, erasure ------------------------------------------------


async def _data_page(
    request: Request, person: Viewer, status_code: int = 200, **extra: Any
) -> Response:
    assert person.org is not None
    org = await app_of(request).accounts.get_org(person.org.id)
    return render(
        request, "settings_data.html", person, status_code=status_code, section="settings",
        tab="data", org=org, choices=retention.CHOICES,
        region=app_of(request).settings.data_region, **extra,
    )  # fmt: skip


@router.get("/data", response_class=HTMLResponse)
async def data_page(request: Request) -> Response:
    return await _data_page(request, await require(request, "manage"))


@router.post("/data/retention", response_class=HTMLResponse)
async def set_retention(request: Request, days: Annotated[str, Form(max_length=6)]) -> Response:
    person = await require(request, "manage", post=True)
    assert person.org is not None
    value = None if days == "forever" else int(days) if days.isdigit() else -1
    if value is not None and value not in retention.CHOICES:
        raise HTTPException(422, "unknown retention")
    await app_of(request).accounts.set_retention(person.org.id, value)
    await _audit(request, person, "data.retention_set", "runs", days=value)
    message = (
        "Runs are kept until you delete them."
        if value is None
        else f"Finished runs older than {value} days are deleted, about once an hour."
    )
    return await _data_page(request, person, message=message)


@router.post("/data/delete-organization")
async def delete_organization(
    request: Request, confirm: Annotated[str, Form(max_length=80)] = ""
) -> Response:
    """Erasure: the owner deletes the organization and everything it holds."""
    person = await require(request, "manage", post=True)
    assert person.org is not None
    if person.role != "owner":
        raise HTTPException(403, "only the owner can delete the organization")
    if confirm.strip() != person.org.name:
        return await _data_page(
            request, person, 400, error="Type the organization's name exactly to confirm."
        )
    await retention.delete_organization(app_of(request), person.org.id)
    return RedirectResponse("/onboarding", status_code=303)


# -- usage and plan --------------------------------------------------------------------


async def _usage_page(
    request: Request, person: Viewer, status_code: int = 200, **extra: Any
) -> Response:
    assert person.org is not None
    app = app_of(request)
    org = await app.accounts.get_org(person.org.id)
    assert org is not None
    return render(
        request, "settings_usage.html", person, status_code=status_code, section="settings",
        tab="usage", org=org, used=await usage.usage(app.repo, org), plans=usage.PLANS,
        billing=billing.links(app.settings, org),
        **extra,
    )  # fmt: skip


@router.get("/usage", response_class=HTMLResponse)
async def usage_page(request: Request) -> Response:
    return await _usage_page(request, await require(request, "manage"))


@router.post("/usage/cap", response_class=HTMLResponse)
async def set_cap(request: Request, cap: Annotated[str, Form(max_length=12)] = "") -> Response:
    """An owner's monthly model budget, below the plan's."""
    person = await require(request, "manage", post=True)
    assert person.org is not None
    app = app_of(request)
    value: float | None = None
    if cap.strip():
        try:
            value = round(float(cap), 2)
        except ValueError:
            return await _usage_page(
                request, person, 400, error="Give the cap in dollars, e.g. 25."
            )
        if value < 0:
            return await _usage_page(request, person, 400, error="The cap cannot be negative.")
    await app.accounts.set_usd_cap(person.org.id, value)
    message = (
        "Cap removed: the plan's budget applies."
        if value is None
        else (f"Monthly model budget capped at ${value:.2f}.")
    )
    await _audit(request, person, "usage.cap_set", "monthly model budget", cap=value)
    return await _usage_page(request, person, message=message)


# -- notifications ------------------------------------------------------------------


async def _notify_page(
    request: Request, person: Viewer, status_code: int = 200, **extra: Any
) -> Response:
    assert person.org is not None
    org = await app_of(request).accounts.get_org(person.org.id)
    return render(
        request,
        "settings_notifications.html",
        person,
        status_code=status_code,
        section="settings",
        tab="notifications",
        kind=org.notify_kind if org else None,
        **extra,
    )


async def _stored_webhook(app: App, org_id: str) -> str:
    org = await app.accounts.get_org(org_id)
    if org is None or not org.notify_sealed:
        raise notify.NotifyError("No webhook is stored.")
    return unseal(app.settings, org.notify_sealed, org_id=org_id)


@router.get("/notifications", response_class=HTMLResponse)
async def notifications(request: Request) -> Response:
    return await _notify_page(request, await require(request, "manage"))


@router.post("/notifications", response_class=HTMLResponse)
async def save_notifications(
    request: Request,
    kind: Annotated[str, Form(max_length=10)],
    url: Annotated[str, Form(max_length=1000)] = "",
    test: Annotated[bool, Form()] = False,
) -> Response:
    """Where run messages go: a Slack or Teams incoming webhook, sealed."""
    person = await require(request, "manage", post=True)
    assert person.org is not None
    app = app_of(request)
    if kind == "none":
        await app.accounts.set_notify(person.org.id, None, None)
        await _audit(request, person, "notifications.off", "chat")
        return await _notify_page(request, person, message="Messages turned off.")
    try:
        checked = notify.check_webhook(kind, url)
        sealed = seal(app.settings, url.strip(), org_id=person.org.id)
    except (notify.NotifyError, SealingError) as exc:
        return await _notify_page(request, person, 400, error=str(exc))
    await app.accounts.set_notify(person.org.id, checked, sealed)
    await _audit(request, person, "notifications.set", checked)
    if not test:
        return await _notify_page(
            request, person, message=f"Saved. Runs will message your {checked.title()} channel."
        )
    sample = notify.Message(
        f"Proofline is connected to {person.org.name}",
        "You will get a message when bug reports wait for review or a run fails.",
        (app.settings.public_url or str(request.base_url)).rstrip("/") + "/review",
        "Open Proofline",
    )
    try:
        # The stored webhook, read back: the test proves what was saved works.
        await notify.send(checked, await _stored_webhook(app, person.org.id), sample)
    except (httpx.HTTPError, notify.NotifyError, SealingError) as exc:
        return await _notify_page(
            request, person, 502,
            error=f"Saved, but the test message failed: {type(exc).__name__}: {exc}"[:300],
        )  # fmt: skip
    return await _notify_page(request, person, message="Saved, and a test message was sent.")


# -- API keys ----------------------------------------------------------------------


async def _keys_page(
    request: Request, person: Viewer, status_code: int = 200, **extra: Any
) -> Response:
    assert person.org is not None
    return render(
        request,
        "settings_keys.html",
        person,
        status_code=status_code,
        section="settings",
        tab="keys",
        keys=await app_of(request).accounts.api_keys(person.org.id),
        **extra,
    )


@router.get("/api-keys", response_class=HTMLResponse)
async def api_keys(request: Request) -> Response:
    return await _keys_page(request, await require(request, "manage"))


@router.post("/api-keys", response_class=HTMLResponse)
async def create_key(request: Request, name: Annotated[str, Form(max_length=60)]) -> Response:
    person = await require(request, "manage", post=True)
    assert person.org is not None
    try:
        key, secret = await app_of(request).accounts.create_api_key(
            person.org.id, name, person.user.id
        )
    except AccountError as exc:
        return await _keys_page(request, person, 400, error=str(exc))
    await _audit(request, person, "api_key.created", name)
    return await _keys_page(request, person, new_key=key, secret=secret)


@router.post("/api-keys/{key_id}/revoke", response_class=HTMLResponse)
async def revoke_key(request: Request, key_id: str) -> Response:
    person = await require(request, "manage", post=True)
    assert person.org is not None
    await app_of(request).accounts.revoke_api_key(person.org.id, key_id)
    await _audit(request, person, "api_key.revoked", key_id)
    return await _keys_page(request, person, message="Key revoked. Requests with it now fail.")


# -- projects ----------------------------------------------------------------------


def _verification(project: Project) -> dict[str, str]:
    host = domains.host_of(project.base_url)
    parts = urlsplit(project.base_url)
    return {
        "host": host,
        "txt_name": f"{domains.TXT_LABEL}.{host}",
        "value": domains.expected_value(project.verification_token),
        "file_url": f"{parts.scheme}://{parts.netloc}{domains.WELL_KNOWN}",
    }


async def _project_or_404(request: Request, person: Viewer, slug: str) -> Project:
    assert person.org is not None
    app = app_of(request)
    project = await app.accounts.get_project(person.org.id, slug)
    if project is None:
        raise HTTPException(404, "no such project")
    return await projects.sync_sample(app.accounts, app.registry, project)


async def _project_page(
    request: Request, person: Viewer, project: Project, status_code: int = 200, **extra: Any
) -> Response:
    runs = await app_of(request).repo.list_runs(20, project_id=project.id)
    verified = projects.is_verified(project)
    tracker = (project.tracker or {}).get("kind", "local")
    setup = [
        ("Describe the application", "Stories and API document saved.", True, "#edit"),
        ("Prove the domain is yours", "A DNS record or a small file; the sample is already proven.",
         verified, "#verify"),
        ("Give tests a way to sign in", "Optional: a test account or token, so no test guesses.",
         bool(project.access_mode), "#access"),
        ("Choose where approved bugs go", "Optional: GitHub, Jira, Linear, or keep them here.",
         tracker != "local", "#tracker"),
        ("Start the first run", "About 10 to 15 minutes; you can follow every stage.",
         bool(runs), "#runs"),
    ]  # fmt: skip
    return render(
        request,
        "project.html",
        person,
        status_code=status_code,
        section="projects",
        project=project,
        verified=verified,
        sample=projects.is_sample(project),
        setup=setup if not runs and person.can_manage else None,
        next_run=scheduling.next_slot(project.schedule or "", project.schedule_hour or 0, utcnow()),
        check=_verification(project),
        runs=runs,
        **extra,
    )


async def _text_of(upload: UploadFile | None, pasted: str | None) -> str:
    """A file the user picked wins over text pasted into the box."""
    if upload is not None and upload.filename:
        data = await upload.read(projects.MAX_INPUT_BYTES + 1)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise projects.ProjectError(f"{upload.filename} is not UTF-8 text.") from exc
    return (pasted or "").strip()


@router.get("/projects", response_class=HTMLResponse)
async def project_list(request: Request) -> Response:
    person = await require(request)
    assert person.org is not None
    items = await app_of(request).accounts.projects(person.org.id)
    return render(
        request,
        "settings_projects.html",
        person,
        section="projects",
        tab="projects",
        projects=[(p, projects.is_verified(p)) for p in items],
    )


def _new_form(request: Request, person: Viewer, status_code: int = 200, **extra: Any) -> Response:
    return render(
        request,
        "project_new.html",
        person,
        status_code=status_code,
        section="projects",
        welcome=request.query_params.get("welcome") == "1",
        sample=projects.sample_target(app_of(request).registry) is not None,
        **extra,
    )


async def _check_project_quota(request: Request, person: Viewer) -> None:
    """The plan's number of projects; the sample project does not count."""
    assert person.org is not None
    accounts = app_of(request).accounts
    org = await accounts.get_org(person.org.id)
    if org is None or org.id == tenancy.DEFAULT_ORG:
        return
    plan = usage.plan_of(org)
    own = [p for p in await accounts.projects(org.id) if not projects.is_sample(p)]
    if len(own) >= plan.projects:
        raise projects.ProjectError(
            f"The {plan.name} plan includes {plan.projects} project"
            f"{'' if plan.projects == 1 else 's'}. Upgrade in Settings → Usage to add more."
        )


@router.get("/projects/new", response_class=HTMLResponse)
async def new_project(request: Request) -> Response:
    return _new_form(request, await require(request, "manage"), value={"test_env": False})


@router.post("/projects/new", response_class=HTMLResponse)
async def create_project(
    request: Request,
    name: Annotated[str, Form(max_length=80)],
    base_url: Annotated[str, Form(max_length=300)],
    test_env: Annotated[bool, Form()] = False,
    stories_text: Annotated[str | None, Form(max_length=projects.MAX_INPUT_BYTES)] = None,
    openapi_text: Annotated[str | None, Form(max_length=projects.MAX_INPUT_BYTES)] = None,
    stories_file: UploadFile | None = None,
    openapi_file: UploadFile | None = None,
) -> Response:
    person = await require(request, "manage", post=True)
    assert person.org is not None
    value = {"name": name, "base_url": base_url, "test_env": test_env,
             "stories_text": stories_text or "", "openapi_text": openapi_text or ""}  # fmt: skip
    try:
        await _check_project_quota(request, person)
        if not name.strip():
            raise projects.ProjectError("Give the project a name.")
        url = projects.check_base_url(base_url)
        stories = await _text_of(stories_file, stories_text)
        openapi = await _text_of(openapi_file, openapi_text)
        projects.check_stories(stories)
        projects.check_openapi(openapi)
        project = await app_of(request).accounts.create_project(
            person.org.id,
            person.user.id,
            slug=slugify(name, max_length=63),
            name=name.strip(),
            base_url=url,
            test_env=test_env,
            stories=stories,
            openapi=openapi,
        )
    except (projects.ProjectError, AccountError) as exc:
        return _new_form(request, person, 400, error=str(exc), value=value)
    await _audit(request, person, "project.created", project.slug, base_url=project.base_url)
    return RedirectResponse(f"/settings/projects/{project.slug}?created=1", status_code=303)


@router.post("/projects/sample")
async def add_sample_project(request: Request) -> Response:
    """One click to a project that can run at once: the deployment's sample app."""
    person = await require(request, "manage", post=True)
    assert person.org is not None
    app = app_of(request)
    try:
        project = await projects.add_sample(
            app.accounts, app.registry, person.org.id, person.user.id
        )
    except projects.ProjectError as exc:
        return _new_form(request, person, 404, error=str(exc), value={"test_env": False})
    await _audit(request, person, "project.sample_added", project.slug)
    return RedirectResponse(f"/settings/projects/{project.slug}?created=1", status_code=303)


@router.post("/projects/new/import", response_class=HTMLResponse)
async def import_into_new_project(
    request: Request,
    name: Annotated[str, Form(max_length=80)] = "",
    base_url: Annotated[str, Form(max_length=300)] = "",
    test_env: Annotated[bool, Form()] = False,
    openapi_text: Annotated[str | None, Form(max_length=projects.MAX_INPUT_BYTES)] = None,
    stories_import: UploadFile | None = None,
) -> Response:
    """Turn a Jira, Linear or GitHub export into user stories, for review in the form."""
    person = await require(request, "manage", post=True)
    value = {"name": name, "base_url": base_url, "test_env": test_env,
             "openapi_text": openapi_text or ""}  # fmt: skip
    if stories_import is None or not stories_import.filename:
        return _new_form(request, person, 400, error="Choose an export file to import.",
                         value=value)  # fmt: skip
    data = await stories_import.read(projects.MAX_INPUT_BYTES + 1)
    try:
        if len(data) > projects.MAX_INPUT_BYTES:
            raise importers.StoryImportError("The export is larger than 1 MB.")
        result = importers.import_stories(
            stories_import.filename, data.decode("utf-8", "replace"), name.strip()
        )
    except importers.StoryImportError as exc:
        return _new_form(request, person, 400, error=str(exc), value=value)
    value["stories_text"] = result.yaml_text
    return _new_form(
        request,
        person,
        value=value,
        imported=result,
        message=f"{result.stories} stories and {result.criteria} acceptance criteria imported "
        f"from {result.source}. Review them below, then create the project.",
    )


@router.get("/projects/{slug}", response_class=HTMLResponse)
async def project_detail(request: Request, slug: str, created: bool = False) -> Response:
    person = await require(request)
    project = await _project_or_404(request, person, slug)
    message: str | None = None
    if created and projects.is_sample(project):
        message = "Sample project ready. Its domain is already verified: start a run."
    elif created:
        message = "Project created. Prove you control its domain, then start a run."
    return await _project_page(request, person, project, message=message)


@router.get("/projects/{slug}/dashboard", response_class=HTMLResponse)
async def project_dashboard(request: Request, slug: str) -> Response:
    """What the last 30 days of runs found, cost and saved."""
    person = await require(request)
    project = await _project_or_404(request, person, slug)
    board = await dashboard.build(app_of(request).repo, project)
    return render(
        request, "dashboard.html", person, section="projects", project=project, board=board,
        geometry={"W": dashboard.W, "H": dashboard.H, "PAD": dashboard.PAD},
        assumptions=(dashboard.MINUTES_TO_WRITE, dashboard.MINUTES_TO_CHECK,
                     dashboard.MINUTES_TO_INVESTIGATE),
    )  # fmt: skip


@router.post("/projects/{slug}/verify", response_class=HTMLResponse)
async def verify_project(request: Request, slug: str) -> Response:
    person = await require(request, "manage", post=True)
    project = await _project_or_404(request, person, slug)
    app = app_of(request)
    try:
        found = await app.verifier.verify(project.base_url, project.verification_token)
    except domains.VerificationError as exc:
        return await _project_page(request, person, project, 400,
                                   error=f"Not verified yet: {exc}.")  # fmt: skip
    await app.accounts.update_project(
        project.org_id,
        project.id,
        verified_at=utcnow(),
        verified_host=found.host,
        verified_by=found.method,
    )
    project = await _project_or_404(request, person, slug)
    how = "DNS record" if found.method == "dns" else "file on the site"
    await _audit(
        request, person, "project.verified", project.slug, host=found.host, method=found.method
    )
    return await _project_page(
        request, person, project, message=f"{found.host} is verified (through the {how})."
    )


@router.post("/projects/{slug}/edit", response_class=HTMLResponse)
async def edit_project(
    request: Request,
    slug: str,
    name: Annotated[str, Form(max_length=80)],
    base_url: Annotated[str, Form(max_length=300)],
    test_env: Annotated[bool, Form()] = False,
    stories_file: UploadFile | None = None,
    openapi_file: UploadFile | None = None,
) -> Response:
    """Change the details; new files replace the old ones. A new host must be verified again."""
    person = await require(request, "manage", post=True)
    project = await _project_or_404(request, person, slug)
    fields: dict[str, object] = {"name": name.strip() or project.name, "test_env": test_env}
    try:
        fields["base_url"] = projects.check_base_url(base_url)
        if stories_file is not None and stories_file.filename:
            fields["stories"] = await _text_of(stories_file, None)
            projects.check_stories(str(fields["stories"]))
        if openapi_file is not None and openapi_file.filename:
            fields["openapi"] = await _text_of(openapi_file, None)
            projects.check_openapi(str(fields["openapi"]))
    except projects.ProjectError as exc:
        return await _project_page(request, person, project, 400, error=str(exc))
    if domains.host_of(str(fields["base_url"])) != project.verified_host:
        fields |= {"verified_at": None, "verified_host": None, "verified_by": None}
    await app_of(request).accounts.update_project(project.org_id, project.id, **fields)
    project = await _project_or_404(request, person, slug)
    await _audit(request, person, "project.edited", project.slug, base_url=project.base_url)
    return await _project_page(request, person, project, message="Project saved.")


@router.post("/projects/{slug}/access", response_class=HTMLResponse)
async def project_access(
    request: Request,
    slug: str,
    mode: Annotated[str, Form(max_length=10)],
    header_name: Annotated[str, Form(max_length=64)] = "Authorization",
    header_value: Annotated[str, Form(max_length=4000)] = "",
    login_path: Annotated[str, Form(max_length=300)] = "",
    login_body: Annotated[str, Form(max_length=4000)] = "",
    token_field: Annotated[str, Form(max_length=100)] = "access_token",  # noqa: S107  # a field name
    scheme: Annotated[str, Form(max_length=20)] = "Bearer",
) -> Response:
    """How this project's tests sign in. Stored encrypted; never shown back."""
    person = await require(request, "manage", post=True)
    project = await _project_or_404(request, person, slug)
    app = app_of(request)
    try:
        access = (
            None
            if mode == "none"
            else projects.TestAccess.model_validate(
                {
                    "mode": mode, "header_name": header_name.strip() or "Authorization",
                    "header_value": header_value.strip(), "login_path": login_path.strip(),
                    "login_body": login_body.strip(), "token_field": token_field.strip(),
                    "scheme": scheme.strip(),
                }
            )
        )  # fmt: skip
        await projects.set_access(app.accounts, app.settings, project, access)
    except ValidationError as exc:
        reason = "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())
        return await _project_page(request, person, project, 400, error=f"Test access: {reason}.")
    except SealingError as exc:
        return await _project_page(request, person, project, 409, error=str(exc))
    updated = await _project_or_404(request, person, slug)
    action = "project.access_set" if access else "project.access_removed"
    await _audit(request, person, action, project.slug, mode=access.mode if access else None)
    message = (
        "Test access removed: tests sign in by themselves, from the stories' test data."
        if access is None
        else "Test access saved, encrypted. Every new run's tests use it through auth_api."
    )
    return await _project_page(request, person, updated, message=message)


@router.post("/projects/{slug}/tracker", response_class=HTMLResponse)
async def project_tracker(
    request: Request,
    slug: str,
    kind: Annotated[str, Form(max_length=10)],
    repo: Annotated[str, Form(max_length=140)] = "",
    site: Annotated[str, Form(max_length=200)] = "",
    project_key: Annotated[str, Form(max_length=20)] = "",
    email: Annotated[str, Form(max_length=254)] = "",
    team_id: Annotated[str, Form(max_length=64)] = "",
    token: Annotated[str, Form(max_length=4000)] = "",
) -> Response:
    """Where this project's approved bugs are filed. The token is stored sealed."""
    person = await require(request, "manage", post=True)
    project = await _project_or_404(request, person, slug)
    app = app_of(request)
    values = {"kind": kind, "repo": repo.strip() or None, "site": site.strip().rstrip("/") or None,
              "project_key": project_key.strip().upper() or None,
              "email": email.strip() or None, "team_id": team_id.strip() or None}  # fmt: skip
    try:
        config = TrackerConfig.model_validate(values)
        await projects.set_tracker(app.accounts, app.settings, project, config, token.strip())
    except ValidationError as exc:
        reason = "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())
        return await _project_page(request, person, project, 400, error=f"Tracker: {reason}.")
    except (projects.ProjectError, SealingError) as exc:
        return await _project_page(request, person, project, 400, error=str(exc))
    updated = await _project_or_404(request, person, slug)
    where = {
        "local": "kept in Proofline",
        "github": f"filed in GitHub ({repo.strip()})",
        "jira": f"filed in Jira ({values['project_key']})",
        "linear": "filed in Linear",
    }
    await _audit(request, person, "project.tracker_set", project.slug, kind=config.kind)
    return await _project_page(
        request, person, updated, message=f"Approved bugs are now {where[config.kind]}."
    )


@router.post("/projects/{slug}/schedule", response_class=HTMLResponse)
async def project_schedule(
    request: Request,
    slug: str,
    schedule: Annotated[str, Form(max_length=10)],
    hour: Annotated[int, Form(ge=0, le=23)] = 2,
) -> Response:
    """Run this project every day or every weekday at an hour (UTC)."""
    person = await require(request, "manage", post=True)
    project = await _project_or_404(request, person, slug)
    accounts = app_of(request).accounts
    if schedule not in (*scheduling.SCHEDULES, "off"):
        raise HTTPException(422, "unknown schedule")
    if schedule == "off":
        await accounts.update_project(project.org_id, project.id, schedule=None)
        message = "Scheduled runs turned off."
    else:
        # The first run is at the next slot, not right now.
        await accounts.update_project(
            project.org_id, project.id, schedule=schedule, schedule_hour=hour,
            last_scheduled_at=utcnow(),
        )  # fmt: skip
        when = "every day" if schedule == "daily" else "every weekday"
        message = f"{project.name} now runs {when} at {hour:02d}:00 UTC."
    updated = await _project_or_404(request, person, slug)
    await _audit(
        request, person, "project.schedule_set", project.slug, schedule=schedule, hour=hour
    )
    return await _project_page(request, person, updated, message=message)


@router.post("/projects/{slug}/delete")
async def delete_project(request: Request, slug: str) -> Response:
    person = await require(request, "manage", post=True)
    project = await _project_or_404(request, person, slug)
    await app_of(request).accounts.delete_project(project.org_id, project.id)
    await _audit(request, person, "project.deleted", project.slug)
    return RedirectResponse("/settings/projects", status_code=303)


@router.post("/projects/{slug}/runs")
async def start_project_run(
    request: Request,
    slug: str,
    plan_review: Annotated[bool, Form()] = False,
    fresh: Annotated[bool, Form()] = False,
) -> Response:
    person = await require(request, "review", post=True)
    assert person.org is not None
    project = await _project_or_404(request, person, slug)
    app = app_of(request)
    try:
        run = await projects.start_run(
            app.repo,
            app.settings,
            project,
            person.org,
            RunOptions(plan_review=plan_review, fresh=fresh),
        )
    except (PolicyViolation, UnknownModelPriceError) as exc:
        return await _project_page(request, person, project, 409, error=str(exc))
    await _audit(request, person, "run.started", f"run {run.id}", project=project.slug)
    return RedirectResponse(f"/review/{run.id}", status_code=303)
