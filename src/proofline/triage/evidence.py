"""The evidence section of a bug report, written by code from what the sandbox
recorded, so a reviewer sees the real request and answer, not a model's account."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from proofline.runner.models import CaseResult, HttpExchange


def _block(text: str) -> str:
    text = text.strip().replace("```", "'''")
    return f"```\n{text}\n```" if text else "_(empty)_"


def transcript(case: CaseResult | None) -> str:
    """The exchanges as plain lines, for the analyst: the same facts people see."""
    lines = []
    for e in case.http if case else []:
        sent = f" body {e.request_body[:400]}" if e.request_body else ""
        answer = e.status if e.status is not None else e.error or "no response"
        limit = 4000 if e.kind == "page" else 500
        said = f": {e.response_body[:limit]}" if e.response_body else ""
        opened = "opened page " if e.kind == "page" else ""
        lines.append(f"{opened}{e.method} {e.path}{sent} -> {answer}{said}")
    last = case.last_exchange if case else None
    if last is not None and last.replay_status is not None:
        lines.append(f"(the last request, sent again on its own, answered {last.replay_status})")
    return "\n".join(lines)


def replay_mismatch(exchange: HttpExchange | None) -> str | None:
    """Why a replay undermines the failure, if it does."""
    if exchange is None or exchange.replay_status is None or exchange.status is None:
        return None
    if exchange.replay_status != exchange.status:
        return (
            f"sent again on its own, {exchange.method} {exchange.path} answered "
            f"{exchange.replay_status}, not {exchange.status}: the failure may come from the "
            "test's own steps rather than the application"
        )
    return None


def section(case: CaseResult | None, reruns: list[str]) -> str:
    lines = ["", "## Evidence (recorded by Proofline)", ""]
    if reruns:
        lines.append(f"- Reruns: {', '.join(reruns)} (the failure was rerun before any verdict)")
    last = case.last_exchange if case else None
    if last is None:
        lines.append("- No HTTP exchange was recorded for this test (browser test or no request).")
        return "\n".join(lines) + "\n"
    if last.replay_status is not None:
        same = "same answer" if last.replay_status == last.status else "a different answer"
        lines.append(f"- Replayed once outside the test: {last.replay_status} ({same})")
    elif last.replay_note:
        lines.append(f"- {last.replay_note.capitalize()}")
    lines += ["", f"**Request**: `{last.method} {last.url}`", ""]
    if last.request_body:
        lines += [_block(last.request_body), ""]
    status = last.status if last.status is not None else last.error or "no response"
    lines += [f"**Response**: `{status}`", ""]
    if last.kind != "page":
        lines += [_block(last.response_body), ""]
    screen = next((e for e in reversed(case.http if case else []) if e.kind == "page"), None)
    if screen is not None and screen.response_body:
        lines += ["**What the page showed**", "", _block(screen.response_body), ""]
    earlier = case.http[:-1] if case else []
    if earlier:
        lines.append("**Earlier requests in this test**")
        lines += [f"- `{e.method} {e.path}` → {e.status or e.error}" for e in earlier]
    lines.append("")
    lines.append("_Secrets in bodies are masked by the sandbox._")
    return "\n".join(lines) + "\n"
