"""Mask secrets before text reaches a model, a log or a trace."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

MASK = "***"
_PATTERNS = [
    re.compile(r"(?i)(bearer\s+)[a-z0-9._~+/=-]{16,}"),
    re.compile(r"(?i)\b(api[_-]?key|password|secret|token)(\s*[:=]\s*)(\"?)[^\s\"',}]{6,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
]


class Redactor:
    """Masks registered secrets always, and common secret shapes when ``patterns`` is on.

    Prompts use ``patterns=False``: documented test-user passwords are test data
    the agents need, while real secrets (API keys, tokens) are registered
    explicitly. Logs and traces use ``patterns=True``.
    """

    def __init__(self, secrets: Iterable[str] = (), *, patterns: bool = True) -> None:
        # Longest first, so a secret that contains another is masked whole.
        self._secrets = sorted({s for s in secrets if len(s) >= 6}, key=len, reverse=True)
        self._patterns = patterns

    def __call__(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, MASK)
        if not self._patterns:
            return text
        text = _PATTERNS[0].sub(lambda m: m.group(1) + MASK, text)
        text = _PATTERNS[1].sub(lambda m: m.group(1) + m.group(2) + m.group(3) + MASK, text)
        for pattern in _PATTERNS[2:]:
            text = pattern.sub(MASK, text)
        return text
