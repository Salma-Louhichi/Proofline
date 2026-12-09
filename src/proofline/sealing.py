"""Encryption at rest for customers' test credentials (AES-256-GCM).

The key is ``PROOFLINE_SECRETS_KEY`` (32 bytes, base64) or, when unset, derived
from ``PROOFLINE_SESSION_SECRET`` with HKDF, so a deployment that has sign-in
already has a key. The organization id is bound in as associated data: a value
copied to another organization's row does not decrypt there.
"""

from __future__ import annotations

import base64
import os
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

if TYPE_CHECKING:
    from proofline.config import Settings

PREFIX = "v1:"


class SealingError(Exception):
    """No key is configured, or a value cannot be opened with it."""


def _key(settings: Settings) -> bytes:
    if settings.secrets_key is not None:
        raw = base64.b64decode(settings.secrets_key.get_secret_value())
        if len(raw) != 32:
            raise SealingError("PROOFLINE_SECRETS_KEY must be 32 bytes, base64-encoded")
        return raw
    if settings.session_secret is None:
        raise SealingError(
            "set PROOFLINE_SECRETS_KEY or PROOFLINE_SESSION_SECRET to store test credentials"
        )
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"proofline-sealing-v1")
    return hkdf.derive(settings.session_secret.get_secret_value().encode())


def seal(settings: Settings, plaintext: str, *, org_id: str) -> str:
    nonce = os.urandom(12)
    sealed = AESGCM(_key(settings)).encrypt(nonce, plaintext.encode(), org_id.encode())
    return PREFIX + base64.b64encode(nonce + sealed).decode()


def unseal(settings: Settings, value: str, *, org_id: str) -> str:
    if not value.startswith(PREFIX):
        raise SealingError("unknown sealed value format")
    data = base64.b64decode(value[len(PREFIX) :])
    try:
        return AESGCM(_key(settings)).decrypt(data[:12], data[12:], org_id.encode()).decode()
    except InvalidTag as exc:
        raise SealingError("the stored credentials cannot be opened with this key") from exc
