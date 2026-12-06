"""Sign-in with OpenID Connect, organizations, roles and API keys, end to end
(the fake identity provider is in tests/idp.py)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from fakes import new_run
from idp import SAME, FakeIdP, new_org, sign_in, sso_app, web_client
from proofline import tenancy
from proofline.wiring import App


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        yield app


@pytest.fixture
async def client(state: App) -> AsyncIterator[httpx.AsyncClient]:
    async with web_client(state) as c:
        yield c


async def test_single_sign_on_creates_an_account_then_an_organization(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    login = await client.get("/review/login")
    assert "Continue with Acme SSO" in login.text
    response = await sign_in(client, idp, "alice@acme.test")
    assert response.status_code == 303
    assert response.headers["location"] == "/onboarding"  # no organization yet
    cookie = response.headers["set-cookie"].lower()
    assert "proofline_session=" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    await client.post("/onboarding", data={"name": "Acme Corp"}, headers=SAME)
    page = await client.get("/review")
    assert page.status_code == 200
    assert "Acme Corp" in page.text
    assert "owner" in page.text


@pytest.mark.parametrize("attack", ["state", "nonce", "key"])
async def test_forged_or_replayed_sign_ins_are_refused(
    client: httpx.AsyncClient, idp: FakeIdP, attack: str
) -> None:
    start = await client.get("/auth/start")
    query = parse_qs(urlparse(start.headers["location"]).query)
    idp.nonce = "someone-else" if attack == "nonce" else query["nonce"][0]
    idp.sign_with_other_key = attack == "key"
    idp.claims = {"sub": "x", "email": "eve@evil.test", "email_verified": True}
    state = "guessed" if attack == "state" else query["state"][0]
    response = await client.get("/auth/callback", params={"code": "c", "state": state})
    assert response.status_code == 400
    assert "Sign-in failed" in response.text
    assert "proofline_session" not in response.headers.get("set-cookie", "")


async def test_invitations_need_an_address_the_provider_vouches_for(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    await client.post(
        "/settings/members/invite",
        data={"email": "bob@acme.test", "role": "reviewer"},
        headers=SAME,
    )
    unverified = await sign_in(client, idp, "bob@acme.test", verified=False)
    assert unverified.headers["location"] == "/onboarding"  # not joined
    joined = await sign_in(client, idp, "bob@acme.test", verified=True)
    assert joined.headers["location"] == "/review"
    page = await client.get("/review")
    assert "Acme" in page.text
    assert "reviewer" in page.text


async def test_one_organization_cannot_open_another_organizations_run(
    client: httpx.AsyncClient, idp: FakeIdP, state: App
) -> None:
    other = await new_run(state.repo, state.registry)  # belongs to the default organization
    await new_org(client, idp, "alice@acme.test", "Acme")
    assert other not in (await client.get("/review")).text
    assert (await client.get(f"/review/{other}")).status_code == 404
    assert (
        await client.get(f"/review/{other}/artifact", params={"path": "a.png"})
    ).status_code == 404
    decision = await client.post(f"/review/{other}/test-pr", data={"decision": "approve"},
                                 headers=SAME)  # fmt: skip
    assert "not found" in decision.text.lower() or decision.status_code == 404


async def test_roles_limit_what_members_can_do(
    client: httpx.AsyncClient, idp: FakeIdP, state: App
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    await client.post(
        "/settings/members/invite", data={"email": "val@acme.test", "role": "viewer"}, headers=SAME
    )
    await sign_in(client, idp, "val@acme.test")
    assert (await client.get("/review")).status_code == 200
    assert (await client.get("/settings/members")).status_code == 403
    assert (await client.get("/settings/api-keys")).status_code == 403
    refused = await client.post("/review/any/test-pr", data={"decision": "approve"}, headers=SAME)
    assert refused.status_code == 403


async def test_the_last_owner_cannot_demote_themselves(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    await new_org(client, idp, "solo@acme.test", "Solo")
    page = await client.get("/settings/members")
    user_id = page.text.split('action="/settings/members/')[1].split('"')[0]
    response = await client.post(f"/settings/members/{user_id}", data={"role": "viewer"},
                                 headers=SAME)  # fmt: skip
    assert response.status_code == 400
    assert "at least one owner" in response.text


async def test_api_keys_act_for_their_organization_only(
    client: httpx.AsyncClient, idp: FakeIdP, state: App
) -> None:
    default_run = await new_run(state.repo, state.registry)
    await new_org(client, idp, "ci@acme.test", "Acme")
    page = await client.post("/settings/api-keys", data={"name": "GitHub Actions"}, headers=SAME)
    secret = page.text.split('id="new-secret" type="text" readonly value="')[1].split('"')[0]
    assert secret.startswith("pl_")
    key_header = {"Authorization": f"Bearer {secret}"}
    runs = await client.get("/api/runs", headers=key_header)
    assert runs.status_code == 200
    assert runs.json() == []  # the default organization's run is invisible
    assert (await client.get(f"/api/runs/{default_run}", headers=key_header)).status_code == 404
    # The old shared token still acts for the default organization.
    root = await client.get("/api/runs", headers={"Authorization": "Bearer root-token"})
    assert [r["id"] for r in root.json()] == [default_run]
    key_id = page.text.split('action="/settings/api-keys/')[1].split("/revoke")[0]
    await client.post(f"/settings/api-keys/{key_id}/revoke", headers=SAME)
    assert (await client.get("/api/runs", headers=key_header)).status_code == 401
    with tenancy.system():
        stored = await state.accounts.api_keys(
            (await state.accounts.resolve_session(client.cookies["proofline_session"]))[1].org_id  # type: ignore[index,arg-type]
        )
    assert secret not in repr([k.__dict__ for k in stored])  # only the hash is kept


async def test_sign_out_ends_the_session_on_the_server(
    client: httpx.AsyncClient, idp: FakeIdP, state: App
) -> None:
    await new_org(client, idp, "alice@acme.test", "Acme")
    secret = client.cookies["proofline_session"]
    await client.post("/review/logout", headers=SAME)
    with tenancy.system():
        assert await state.accounts.resolve_session(secret) is None
    client.cookies.set("proofline_session", secret)  # a stolen copy is useless now
    assert (await client.get("/review")).status_code == 303


async def test_an_unreachable_provider_gives_a_clear_page_not_a_crash(
    client: httpx.AsyncClient, idp: FakeIdP, state: App
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("blocked", request=request)

    assert state.oidc is not None
    state.oidc._transport = httpx.MockTransport(down)
    state.oidc._config = None
    response = await client.get("/auth/start")
    assert response.status_code == 503
    assert "Sign-in is unavailable" in response.text
    assert "could not be reached" in response.text
