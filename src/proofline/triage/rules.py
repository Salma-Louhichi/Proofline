"""Deterministic triage. Anything code can decide is not left to a model.

- Flakiness: a failing test is rerun up to 3 times. If any rerun passes, the
  test is flaky; that is measured, not guessed.
- A test that tried to reach a host outside the allowlist is a test bug.
- A test that could not reach the application at all is an environment problem.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from proofline.runner.models import Outcome

RERUNS = 3
Kind = Literal["product_bug", "test_bug", "flaky", "environment"]

_POLICY = re.compile(r"Proofline sandbox: connection to .* is not allowed")
_ENVIRONMENT = re.compile(
    r"ConnectError: \[Errno 111\]|Connection refused|ERR_CONNECTION_REFUSED|"
    r"ERR_NAME_NOT_RESOLVED|Name or service not known|RemoteProtocolError|"
    r"Server disconnected|ConnectTimeout|ConnectTimeoutError|ERR_CONNECTION_TIMED_OUT|"
    r"Network is unreachable|No route to host",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RuleVerdict:
    kind: Kind
    summary: str
    confidence: float = 1.0


def from_reruns(outcomes: list[Outcome]) -> RuleVerdict | None:
    """``outcomes`` are the reruns after the original failure."""
    passed = sum(1 for o in outcomes if o is Outcome.PASSED)
    if passed:
        return RuleVerdict(
            "flaky", f"failed once, then passed {passed} of {len(outcomes)} reruns", 0.95
        )
    return None


def from_message(message: str | None, details: str | None = None) -> RuleVerdict | None:
    text = f"{message or ''}\n{details or ''}"
    if _POLICY.search(text):
        return RuleVerdict("test_bug", "the test tried to reach a host outside the allowlist")
    if _ENVIRONMENT.search(text):
        return RuleVerdict("environment", "the application could not be reached", 0.9)
    return None
