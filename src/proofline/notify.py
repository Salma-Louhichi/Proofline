"""Slack or Microsoft Teams messages when a run needs people or ends.

One incoming webhook per organization, stored sealed (sealing.py). Only the
chat services' own webhook hosts are accepted, so this setting cannot make the
worker call an arbitrary address. A message that cannot be sent is recorded on
the run and never changes its outcome.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

Kind = Literal["slack", "teams"]
_HOSTS: dict[str, tuple[str, ...]] = {
    "slack": ("hooks.slack.com",),
    # Teams "Workflows" webhooks (Power Automate) and the older connectors.
    "teams": (".webhook.office.com", ".logic.azure.com", ".powerplatform.com"),
}
WORTH_A_MESSAGE = {"plan_review", "awaiting_approval", "completed", "failed", "stopped"}


class NotifyError(ValueError):
    """The webhook address is not one of the chat service's own."""


def check_webhook(kind: str, url: str) -> Kind:
    if kind not in _HOSTS:
        raise NotifyError("Choose Slack or Microsoft Teams.")
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    allowed = _HOSTS[kind]
    if parts.scheme != "https" or not any(host == h or host.endswith(h) for h in allowed):
        names = ", ".join(h.lstrip(".") for h in allowed)
        raise NotifyError(f"A {kind.title()} webhook is an https address on {names}.")
    return "slack" if kind == "slack" else "teams"


@dataclass(frozen=True)
class Message:
    title: str
    text: str
    link: str
    link_label: str


def message_for(
    run: Any, org_name: str, base_url: str, bugs: int, known: int = 0
) -> Message | None:
    link = f"{base_url.rstrip('/')}/review/{run.id}"
    summary = (run.execution or {}).get("summary") or {}
    tests = (
        f"{summary.get('passed', 0)} of {summary.get('total', 0)} tests passed"
        if summary
        else "no tests ran"
    )
    state = str(run.state)
    if state == "awaiting_approval":
        title = f"{bugs} bug report(s) wait for review on {run.target}"
        more = f" · {known} already reported, still failing" if known else ""
        return Message(title, f"{org_name} · {tests}{more} · cost ${run.cost_usd:.2f}", link,
                       "Review")  # fmt: skip
    if state == "plan_review":
        return Message(f"A test plan for {run.target} waits for approval", org_name, link,
                       "Review the plan")  # fmt: skip
    if state == "completed" and known:
        return Message(f"{run.target}: {known} reported bug(s) still failing",
                       f"{org_name} · {tests} · nothing new", link, "Open the run")  # fmt: skip
    if state == "completed":
        return Message(f"{run.target}: no product bug found", f"{org_name} · {tests}", link,
                       "Open the run")  # fmt: skip
    if state in ("failed", "stopped"):
        why = run.stop_reason or state
        return Message(f"A run on {run.target} {state}", f"{org_name} · {why}", link,
                       "Open the run")  # fmt: skip
    return None


def payload(kind: Kind, message: Message) -> dict[str, Any]:
    if kind == "slack":
        return {
            "text": f"{message.title} ({message.link})",
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn",
                 "text": f"*{message.title}*\n{message.text}"}},
                {"type": "actions", "elements": [{"type": "button", "url": message.link,
                 "text": {"type": "plain_text", "text": message.link_label}}]},
            ],
        }  # fmt: skip
    card = {
        "$schema": "https://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": [
            {"type": "TextBlock", "text": message.title, "weight": "Bolder", "wrap": True},
            {"type": "TextBlock", "text": message.text, "wrap": True, "isSubtle": True},
        ],
        "actions": [{"type": "Action.OpenUrl", "title": message.link_label, "url": message.link}],
    }
    return {
        "type": "message",
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}
        ],
    }


async def send(
    kind: Kind, url: str, message: Message, transport: httpx.AsyncBaseTransport | None = None
) -> None:
    check_webhook(kind, url)  # checked again: the stored value is only trusted once valid
    async with httpx.AsyncClient(transport=transport, timeout=10.0) as client:
        response = await client.post(url, json=payload(kind, message))
    if response.status_code >= 400:
        raise httpx.HTTPStatusError(
            f"{kind} answered {response.status_code}", request=response.request, response=response
        )
