"""Sign-in with OpenID Connect, organizations, roles and API keys, end to end.

A fake identity provider (discovery, JWKS, token endpoint) signs real RS256 ID
tokens, so the whole flow runs: redirect, state and nonce, code exchange,
signature check, user, invitation, session, organization scope.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from fakes import KEYS, FakeSandbox, ScriptedLLM, make_engine_for, new_run
from proofline import tenancy
from proofline.api.app import create_app
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.storage.repo import Repository, make_engine
from proofline.web.oidc import OIDCClient
from proofline.wiring import App

ISSUER = "https://idp.test"
CLIENT = "proofline-client"
SAME = {"origin": "http://proofline"}


class FakeIdP:
    """Just enough of an OpenID provider; `claims` are what the next ID token says."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.claims: dict[str, Any] = {}
        self.nonce = ""
        self.sign_with_other_key = False

    def jwks(self) -> dict[str, Any]:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}

    def id_token(self) -> str:
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT, "iat": now, "exp": now + 300,
                  "nonce": self.nonce, **self.claims}  # fmt: skip
        key = self.other_key if self.sign_with_other_key else self.key
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/jwks",
            })  # fmt: skip
        if path == "/jwks":
            return httpx.Response(200, json=self.jwks())
        if path == "/token":
            form = parse_qs(request.content.decode())
            assert form["code_verifier"][0]  # PKCE is always sent
            return httpx.Response(200, json={"id_token": self.id_token()})
        return httpx.Response(404)


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    repo = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repo.create_schema()
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    settings = Settings(
        _env_file=None,
        api_token=SecretStr("root-token"),
        llm_model="fake",
        approval_private_key=SecretStr(KEYS[0]),
        oidc_provider_name="Acme SSO",
    )
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox())
    oidc = OIDCClient(
        issuer=ISSUER,
        client_id=CLIENT,
        client_secret="s",
        transport=httpx.MockTransport(idp.handler),
    )
    yield App(settings, repo, registry, engine, oidc)
    await repo.engine.dispose()


@pytest.fixture
async def client(state: App) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(state)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proofline") as c,
    ):
        yield c


async def sign_in(
    client: httpx.AsyncClient, idp: FakeIdP, email: str, *, verified: bool = True
) -> httpx.Response:
    client.cookies.clear()
    start = await client.get("/auth/start", params={"next": "/review"})
    assert start.status_code == 303
    query = parse_qs(urlparse(start.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"]
    idp.nonce = query["nonce"][0]
    idp.claims = {"sub": f"sub-{email}", "email": email, "name": email.split("@")[0].title(),
                  "email_verified": verified}  # fmt: skip
    return await client.get("/auth/callback", params={"code": "c", "state": query["state"][0]})


async def new_org(client: httpx.AsyncClient, idp: FakeIdP, email: str, name: str) -> None:
    first = await sign_in(client, idp, email)
    assert first.headers["location"] == "/onboarding"
    created = await client.post("/onboarding", data={"name": name}, headers=SAME)
    assert created.status_code == 303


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
