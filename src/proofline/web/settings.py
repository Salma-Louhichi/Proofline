"""Organization settings: members and invitations, API keys (owners and admins)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from proofline.storage.accounts import ROLES, AccountError, Role
from proofline.web.auth import Viewer, app_of, require

router = APIRouter(prefix="/settings", include_in_schema=False)


def render(
    request: Request, name: str, person: Viewer, status_code: int = 200, **extra: Any
) -> Response:
    from proofline.web.routes import templates

    context = {"viewer": person, "reviewer": person.name, "roles": ROLES, **extra}
    return templates.TemplateResponse(request, name, context, status_code=status_code)


@router.get("", include_in_schema=False)
async def settings_home() -> Response:
    return RedirectResponse("/settings/projects", status_code=303)


# -- members -----------------------------------------------------------------------


async def _members_page(
    request: Request, person: Viewer, status_code: int = 200, **extra: Any
) -> Response:
    accounts = app_of(request).accounts
    assert person.org is not None
    return render(
        request,
        "settings_members.html",
        person,
        status_code=status_code,
        section="settings",
        tab="members",
        members=await accounts.members(person.org.id),
        invitations=await accounts.invitations(person.org.id),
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
    if role == "owner" and person.role != "owner":
        raise HTTPException(403, "only an owner can invite another owner")
    try:
        await app_of(request).accounts.invite(person.org.id, email, role, person.user.id)
    except AccountError as exc:
        return await _members_page(request, person, 400, error=str(exc))
    return await _members_page(
        request,
        person,
        message=f"Invitation recorded. {email.strip().lower()} joins as {role} the next "
        "time they sign in with that address.",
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
    if person.role != "owner" and "owner" in (current, role):
        raise HTTPException(403, "only an owner can change an owner")
    new_role: Role | None = None if role == "remove" else _role(role)
    try:
        await accounts.set_role(person.org.id, user_id, new_role)
    except AccountError as exc:
        return await _members_page(request, person, 400, error=str(exc))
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
    return await _members_page(request, person, message="Invitation withdrawn.")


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
    return await _keys_page(request, person, new_key=key, secret=secret)


@router.post("/api-keys/{key_id}/revoke", response_class=HTMLResponse)
async def revoke_key(request: Request, key_id: str) -> Response:
    person = await require(request, "manage", post=True)
    assert person.org is not None
    await app_of(request).accounts.revoke_api_key(person.org.id, key_id)
    return await _keys_page(request, person, message="Key revoked. Requests with it now fail.")
