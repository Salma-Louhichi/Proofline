"""A fake OpenID Connect provider and a signed-in test client, for web tests.

The provider (discovery, JWKS, token endpoint) signs real RS256 ID tokens, so
the whole sign-in flow runs: redirect, state and nonce, code exchange,
signature check, user, invitation, session, organization scope.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from fakes import KEYS, FakeSandbox, ScriptedLLM, make_engine_for
from proofline.api.app import create_app
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.storage.repo import Repository, make_engine
from proofline.web.oidc import OIDCClient, ProviderMetadata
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

    def metadata(self) -> ProviderMetadata:
        return ProviderMetadata(
            issuer=ISSUER, authorization_endpoint=f"{ISSUER}/authorize", jwks=self.jwks()
        )


def no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"pinned sign-in must not call the provider: {request.url}")


@asynccontextmanager
async def sso_app(
    tmp_path: Path, repo_root: Path, idp: FakeIdP, *, pinned: bool = False
) -> AsyncIterator[App]:
    """pinned: the provider's metadata is configured, and any call to it fails the test."""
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
        client_secret="" if pinned else "s",
        metadata=idp.metadata() if pinned else None,
        transport=httpx.MockTransport(no_network if pinned else idp.handler),
    )
    try:
        yield App(settings, repo, registry, engine, oidc)
    finally:
        await repo.engine.dispose()


@asynccontextmanager
async def web_client(state: App) -> AsyncIterator[httpx.AsyncClient]:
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
