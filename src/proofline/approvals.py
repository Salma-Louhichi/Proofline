"""Signed approval tokens.

The review UI (API) signs every human approval with an Ed25519 private key.
``tracker-mcp`` holds only the public key and refuses to file an issue or open
a pull request unless the token is valid, unexpired, for that exact item and
that exact content (its SHA-256). So neither a model nor the worker can publish
anything a human did not approve, or change it after approval.

Token format: ``base64url(json payload) + "." + base64url(signature)``.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import BaseModel

Kind = Literal["plan", "issue", "test_pr"]
MAX_AGE = timedelta(days=7)


class ApprovalError(PermissionError):
    """The token is missing, forged, expired, or for something else."""


class ApprovalClaims(BaseModel):
    run_id: str
    kind: Kind
    item_id: str
    content_sha256: str
    approver: str
    approved_at: datetime
    # The signed-in person (their user id) and their organization; None for decisions
    # made with the API token or from the CLI. Part of what is signed.
    approver_id: str | None = None
    org_id: str | None = None


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def generate_keypair() -> tuple[str, str]:
    """(private, public) as base64 of raw bytes, suitable for environment variables."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return base64.b64encode(private).decode(), base64.b64encode(public).decode()


def _private(key: str) -> Ed25519PrivateKey:
    """Raw base64 (``proofline keys generate``) or PEM (Terraform's ``tls_private_key``)."""
    if key.lstrip().startswith("-----BEGIN"):
        loaded = serialization.load_pem_private_key(key.encode(), password=None)
        if not isinstance(loaded, Ed25519PrivateKey):
            raise ApprovalError("approval key is not Ed25519")
        return loaded
    return Ed25519PrivateKey.from_private_bytes(base64.b64decode(key))


def _public(key: str) -> Ed25519PublicKey:
    if key.lstrip().startswith("-----BEGIN"):
        loaded = serialization.load_pem_public_key(key.encode())
        if not isinstance(loaded, Ed25519PublicKey):
            raise ApprovalError("approval key is not Ed25519")
        return loaded
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(key))


def sign(private_key_b64: str, claims: ApprovalClaims) -> str:
    key = _private(private_key_b64)
    payload = json.dumps(claims.model_dump(mode="json"), sort_keys=True).encode()
    return f"{_b64(payload)}.{_b64(key.sign(payload))}"


def verify(
    public_key_b64: str,
    token: str,
    *,
    run_id: str,
    kind: Kind,
    item_id: str,
    content: str,
    now: datetime | None = None,
) -> ApprovalClaims:
    try:
        payload_part, signature_part = token.split(".", 1)
        payload, signature = _unb64(payload_part), _unb64(signature_part)
        _public(public_key_b64).verify(signature, payload)
        claims = ApprovalClaims.model_validate_json(payload)
    except (ValueError, InvalidSignature) as exc:
        raise ApprovalError("approval token is invalid") from exc
    if (claims.run_id, claims.kind, claims.item_id) != (run_id, kind, item_id):
        raise ApprovalError("approval token is for a different item")
    if claims.content_sha256 != content_hash(content):
        raise ApprovalError("content changed after approval")
    if (now or datetime.now(UTC)) - claims.approved_at > MAX_AGE:
        raise ApprovalError("approval token has expired")
    return claims


def issue_content(title: str, body: str) -> str:
    """What an issue approval covers: exactly this title and body."""
    return f"{title}\n\n{body}"


def pr_content(files: dict[str, str]) -> str:
    """What a test-PR approval covers: exactly these paths and contents."""
    return json.dumps(files, sort_keys=True)
