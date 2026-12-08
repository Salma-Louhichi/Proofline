"""Sign-in with an OpenID Connect provider (Microsoft Entra ID, Auth0, Okta, ...).

Two ways, one check. By default: authorization code flow with PKCE; the server
fetches the provider's metadata and keys and exchanges the code. With pinned
metadata (``ProviderMetadata``: issuer, authorization endpoint and keys, supplied
at deploy time) the server never calls the provider: it asks for the ID token
itself, which the provider posts back through the browser (``form_post``). That
is for deployments whose network allows no egress to the internet (ADR-015).

Either way the state, nonce and code verifier travel in a short-lived signed
cookie, and the ID token's signature is checked against the provider's keys
(JWKS), along with its issuer, audience, expiry and nonce. Proofline never sees
a password.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

LOGIN_TTL_S = 600
_ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"]


class SignInError(Exception):
    """The provider's answer cannot be trusted; the user signs in again."""


@dataclass(frozen=True)
class Identity:
    issuer: str
    subject: str
    email: str
    name: str
    email_verified: bool


@dataclass(frozen=True)
class ProviderMetadata:
    """What the server would otherwise fetch from the provider, pinned at deploy time."""

    issuer: str
    authorization_endpoint: str
    jwks: dict[str, Any]

    @classmethod
    def parse(cls, text: str) -> ProviderMetadata:
        """JSON ``{"issuer", "authorization_endpoint", "jwks": {"keys": [...]}}``."""
        try:
            data = json.loads(text)
            issuer, endpoint, jwks = data["issuer"], data["authorization_endpoint"], data["jwks"]
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f"OIDC metadata is not valid: {exc!r}") from exc
        if not all(isinstance(v, str) and v.startswith("https://") for v in (issuer, endpoint)):
            raise ValueError("OIDC metadata: issuer and authorization_endpoint must be https URLs")
        keys = jwks.get("keys") if isinstance(jwks, dict) else None
        if not isinstance(keys, list) or not keys:
            raise ValueError("OIDC metadata: jwks has no keys")
        for jwk in keys:
            try:
                jwt.PyJWK(jwk)
            except (jwt.PyJWTError, TypeError, KeyError, ValueError) as exc:
                raise ValueError(f"OIDC metadata: unusable key {jwk.get('kid')!r}") from exc
        return cls(issuer=issuer, authorization_endpoint=endpoint, jwks={"keys": keys})


@dataclass(frozen=True)
class LoginState:
    state: str
    nonce: str
    verifier: str
    next: str


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def seal(secret: str, payload: dict[str, Any]) -> str:
    """payload + expiry, HMAC-SHA256 signed (not encrypted: it holds no secret the
    browser should not see; the code verifier is useless without the client secret)."""
    body = _b64(json.dumps({**payload, "exp": int(time.time()) + LOGIN_TTL_S}).encode())
    mac = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(mac)}"


def unseal(secret: str, token: str) -> dict[str, Any]:
    try:
        body, mac = token.split(".", 1)
        expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(mac)):
            raise SignInError("sign-in state was tampered with")
        payload: dict[str, Any] = json.loads(_unb64(body))
    except ValueError as exc:  # json.JSONDecodeError included
        raise SignInError("sign-in state is unreadable") from exc
    if payload.get("exp", 0) < time.time():
        raise SignInError("sign-in took too long; try again")
    return payload


class OIDCClient:
    def __init__(
        self,
        *,
        issuer: str,
        client_id: str,
        client_secret: str,
        scopes: str = "openid email profile",
        trust_email: bool = False,
        metadata: ProviderMetadata | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.issuer = issuer.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.scopes = scopes
        # Entra ID work accounts have no email_verified claim; the tenant manages
        # the addresses, so a deployment may choose to trust them.
        self.trust_email = trust_email
        self._transport = transport
        self._config: dict[str, Any] | None = None
        self._jwks: dict[str, Any] | None = None
        # Pinned metadata: no call to the provider, ever; the ID token comes back
        # through the browser instead of from the token endpoint.
        self.form_post = metadata is not None
        if metadata is not None:
            if metadata.issuer.rstrip("/") != self.issuer:
                raise ValueError(f"OIDC metadata is for {metadata.issuer}, not the issuer {issuer}")
            self._config = {
                "issuer": metadata.issuer,
                "authorization_endpoint": metadata.authorization_endpoint,
            }
            self._jwks = metadata.jwks

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, timeout=10.0)

    async def config(self) -> dict[str, Any]:
        if self._config is None:
            try:
                async with self._http() as http:
                    response = await http.get(f"{self.issuer}/.well-known/openid-configuration")
                    response.raise_for_status()
                    self._config = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise SignInError(
                    f"the identity provider could not be reached ({type(exc).__name__})"
                ) from exc
        return self._config

    async def _keys(self, *, refresh: bool = False) -> dict[str, Any]:
        if self._jwks is None or refresh:
            try:
                async with self._http() as http:
                    response = await http.get((await self.config())["jwks_uri"])
                    response.raise_for_status()
                    self._jwks = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise SignInError("the identity provider's keys could not be fetched") from exc
        return self._jwks

    def new_login(self, next_url: str) -> LoginState:
        return LoginState(
            state=secrets.token_urlsafe(24),
            nonce=secrets.token_urlsafe(24),
            verifier=secrets.token_urlsafe(48),
            next=next_url,
        )

    async def authorize_url(self, login: LoginState, redirect_uri: str) -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": self.scopes,
            "state": login.state,
            "nonce": login.nonce,
        }
        if self.form_post:
            # Only an ID token (no access token), posted, so it stays out of URLs and logs.
            params |= {"response_type": "id_token", "response_mode": "form_post"}
        else:
            challenge = _b64(hashlib.sha256(login.verifier.encode()).digest())
            params |= {
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        return f"{(await self.config())['authorization_endpoint']}?{urlencode(params)}"

    async def finish(self, *, code: str, login: LoginState, redirect_uri: str) -> Identity:
        """Exchange the code, verify the ID token, return who signed in."""
        if self.form_post:
            raise SignInError("this deployment expects an ID token, not a code")
        token_endpoint = (await self.config())["token_endpoint"]
        try:
            async with self._http() as http:
                response = await http.post(
                    token_endpoint,
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": redirect_uri,
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "code_verifier": login.verifier,
                    },
                    headers={"Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise SignInError("the identity provider could not be reached") from exc
        if response.status_code != 200:
            raise SignInError(f"the provider refused the sign-in ({response.status_code})")
        id_token = response.json().get("id_token")
        if not isinstance(id_token, str):
            raise SignInError("the provider returned no ID token")
        return await self.finish_id_token(id_token=id_token, login=login)

    async def finish_id_token(self, *, id_token: str, login: LoginState) -> Identity:
        """Verify an ID token (from the token endpoint or posted back), return who signed in."""
        claims = await self._verify(id_token)
        if not secrets.compare_digest(str(claims.get("nonce", "")), login.nonce):
            raise SignInError("the ID token is not for this sign-in")
        email = str(claims.get("email") or claims.get("preferred_username") or "").lower()
        if "@" not in email:
            raise SignInError("the provider did not share an email address")
        return Identity(
            issuer=str(claims["iss"]),
            subject=str(claims["sub"]),
            email=email,
            name=str(claims.get("name") or email),
            email_verified=claims.get("email_verified") is True or self.trust_email,
        )

    async def _verify(self, id_token: str) -> dict[str, Any]:
        try:
            kid = jwt.get_unverified_header(id_token).get("kid")
            key = await self._key(kid)
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key=key,
                algorithms=_ALGORITHMS,
                audience=self.client_id,
                issuer=(await self.config())["issuer"],
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
                leeway=60,
            )
        except jwt.PyJWTError as exc:
            raise SignInError(f"the ID token is invalid: {exc}") from exc
        return claims

    async def _key(self, kid: str | None) -> Any:
        # Keys rotate: refetch once on an unknown kid. Pinned keys are renewed by a deploy.
        for refresh in (False,) if self.form_post else (False, True):
            for jwk in (await self._keys(refresh=refresh)).get("keys", []):
                if kid is None or jwk.get("kid") == kid:
                    return jwt.PyJWK(jwk).key
        if self.form_post:
            raise SignInError(
                "the provider's signing key changed; redeploy to pick up the new keys"
            )
        raise SignInError("the ID token is signed with an unknown key")
