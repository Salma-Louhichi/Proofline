"""Sign-in when the server cannot reach the identity provider (ADR-015): the
provider's metadata and keys are pinned, and the ID token is posted back through
the browser. Any call from the server to the provider fails these tests."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from pydantic import SecretStr

from idp import CLIENT, ISSUER, FakeIdP, sso_app, web_client
from proofline.config import Settings
from proofline.web.oidc import ProviderMetadata
from proofline.wiring import App, oidc_client


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp, pinned=True) as app:
        yield app


@pytest.fixture
async def client(state: App) -> AsyncIterator[httpx.AsyncClient]:
    async with web_client(state) as c:
        yield c


async def _start(client: httpx.AsyncClient, idp: FakeIdP, email: str) -> dict[str, list[str]]:
    client.cookies.clear()
    start = await client.get("/auth/start", params={"next": "/review"})
    assert start.status_code == 303
    query = parse_qs(urlparse(start.headers["location"]).query)
    idp.nonce = query["nonce"][0]
    idp.claims = {"sub": f"sub-{email}", "email": email, "email_verified": True}
    return query


async def test_the_provider_posts_the_id_token_back_and_the_server_never_calls_it(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    query = await _start(client, idp, "ada@acme.test")
    assert query["response_type"] == ["id_token"]
    assert query["response_mode"] == ["form_post"]
    assert "code_challenge" not in query  # no code, so nothing to protect with PKCE

    # A cross-site POST from the provider's page: no Origin of ours, and none is needed.
    back = await client.post(
        "/auth/callback",
        data={"id_token": idp.id_token(), "state": query["state"][0]},
        headers={"origin": ISSUER},
    )
    assert back.status_code == 303
    assert back.headers["location"] == "/onboarding"
    page = await client.get("/onboarding")
    assert page.status_code == 200


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        ("state", "does not match this browser"),
        ("nonce", "not for this sign-in"),
        ("signature", "ID token is invalid"),
        ("kid", "redeploy to pick up the new keys"),
        ("missing", "sent no ID token"),
    ],
)
async def test_a_forged_or_misdirected_token_is_refused(
    client: httpx.AsyncClient, idp: FakeIdP, tamper: str, message: str
) -> None:
    query = await _start(client, idp, "eve@evil.test")
    state = query["state"][0]
    if tamper == "state":
        state = "another-browser"
    elif tamper == "nonce":
        idp.nonce = "replayed"
    elif tamper == "signature":
        idp.sign_with_other_key = True
    token = idp.id_token()
    if tamper == "kid":
        idp.sign_with_other_key = True
        token = _with_kid(idp, "rotated")
    form = {"state": state} if tamper == "missing" else {"id_token": token, "state": state}
    back = await client.post("/auth/callback", data=form)
    assert back.status_code == 400
    assert message in back.text
    assert "proofline_session" not in back.cookies


async def test_without_the_login_cookie_a_posted_token_is_refused(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    query = await _start(client, idp, "ada@acme.test")
    client.cookies.clear()  # e.g. the browser did not send it back
    back = await client.post(
        "/auth/callback", data={"id_token": idp.id_token(), "state": query["state"][0]}
    )
    assert back.status_code == 400


async def test_the_login_cookie_survives_the_cross_site_post_on_https(
    state: App, client: httpx.AsyncClient
) -> None:
    state.settings.public_url = "https://proofline.example"
    start = await client.get("/auth/start")
    cookie = start.headers["set-cookie"].lower()
    assert "samesite=none" in cookie
    assert "secure" in cookie
    assert "httponly" in cookie


async def test_a_code_deployment_does_not_accept_posted_tokens(
    tmp_path: Path, repo_root: Path, idp: FakeIdP
) -> None:
    async with sso_app(tmp_path, repo_root, idp) as app, web_client(app) as c:
        start = await c.get("/auth/start")
        assert "samesite=lax" in start.headers["set-cookie"].lower()
        back = await c.post("/auth/callback", data={"id_token": idp.id_token(), "state": "s"})
        assert back.status_code == 404


def _with_kid(idp: FakeIdP, kid: str) -> str:
    import jwt

    claims = jwt.decode(idp.id_token(), options={"verify_signature": False})
    return jwt.encode(claims, idp.other_key, algorithm="RS256", headers={"kid": kid})


# -- configuration -------------------------------------------------------------------


def _settings(*, metadata: str | None = None, secret: str | None = None) -> Settings:
    return Settings(
        _env_file=None,
        oidc_issuer=ISSUER,
        oidc_client_id=CLIENT,
        oidc_metadata=metadata,
        oidc_client_secret=SecretStr(secret) if secret else None,
    )


def test_pinned_metadata_needs_no_client_secret(idp: FakeIdP) -> None:
    text = json.dumps(idp.metadata().__dict__)
    client = oidc_client(_settings(metadata=text))
    assert client is not None
    assert client.form_post
    assert oidc_client(_settings()) is None  # neither a secret nor metadata
    code = oidc_client(_settings(secret="s"))
    assert code is not None
    assert not code.form_post


def test_metadata_for_another_issuer_stops_the_start(idp: FakeIdP) -> None:
    other = {**idp.metadata().__dict__, "issuer": "https://other.test"}
    with pytest.raises(ValueError, match="not the issuer"):
        oidc_client(_settings(metadata=json.dumps(other)))


@pytest.mark.parametrize(
    "broken",
    [
        "not json",
        "{}",
        '{"issuer": "http://idp.test", "authorization_endpoint": "https://idp.test/a",'
        ' "jwks": {"keys": [{}]}}',
        '{"issuer": "https://idp.test", "authorization_endpoint": "https://idp.test/a",'
        ' "jwks": {"keys": []}}',
        '{"issuer": "https://idp.test", "authorization_endpoint": "https://idp.test/a",'
        ' "jwks": {"keys": [{"kty": "RSA"}]}}',
    ],
)
def test_unusable_metadata_is_rejected(broken: str) -> None:
    with pytest.raises(ValueError, match="OIDC metadata"):
        ProviderMetadata.parse(broken)
