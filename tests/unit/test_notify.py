"""Slack and Teams messages: only the chat services' hosts, the right message per
state, sent once when a run changes state, and never able to break a run."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from fakes import PLAN, FakeSandbox, ScriptedLLM, author, make_engine_for, new_run
from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline import notify, tenancy
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.orchestrator.states import RunState
from proofline.sealing import seal
from proofline.storage.accounts import Accounts
from proofline.storage.repo import Repository, make_engine
from proofline.wiring import App

SLACK = "https://hooks.slack.com/services/T0/B0/xyz"
TEAMS = "https://acme.webhook.office.com/webhookb2/abc"


@pytest.mark.parametrize(
    ("kind", "url"),
    [("slack", SLACK), ("teams", TEAMS),
     ("teams", "https://prod-12.westeurope.logic.azure.com/workflows/1")],
)  # fmt: skip
def test_the_chat_services_own_webhooks_are_accepted(kind: str, url: str) -> None:
    assert notify.check_webhook(kind, url) == kind


@pytest.mark.parametrize(
    ("kind", "url"),
    [
        ("slack", "http://hooks.slack.com/services/x"),  # not https
        ("slack", "https://hooks.slack.com.evil.test/x"),
        ("slack", "https://169.254.169.254/latest/meta-data"),
        ("teams", "https://webhook.office.com.evil.test/x"),
        ("email", SLACK),
    ],
)
def test_anything_else_is_refused(kind: str, url: str) -> None:
    with pytest.raises(notify.NotifyError):
        notify.check_webhook(kind, url)


def _run(state: str, **more: Any) -> SimpleNamespace:
    fields = {"id": "r1", "target": "shop", "state": state, "cost_usd": 0.14,
              "stop_reason": None, "execution": {"summary": {"passed": 30, "total": 36}}}  # fmt: skip
    return SimpleNamespace(**(fields | more))


def test_each_state_says_what_matters() -> None:
    waiting = notify.message_for(_run("awaiting_approval"), "Acme", "https://p.example/", 2)
    assert waiting is not None
    assert waiting.title == "2 bug report(s) wait for review on shop"
    assert "30 of 36 tests passed" in waiting.text
    assert waiting.link == "https://p.example/review/r1"
    failed = notify.message_for(_run("failed", stop_reason="No test could reach"), "A", "", 0)
    assert failed is not None
    assert "No test could reach" in failed.text
    assert notify.message_for(_run("executing"), "A", "", 0) is None

    slack = notify.payload("slack", waiting)
    assert slack["blocks"][1]["elements"][0]["url"] == waiting.link
    teams = notify.payload("teams", waiting)
    card = teams["attachments"][0]["content"]
    assert card["type"] == "AdaptiveCard"
    assert card["actions"][0]["url"] == waiting.link


async def test_send_posts_once_and_reports_failures() -> None:
    seen: list[httpx.Request] = []

    def chat(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200 if len(seen) == 1 else 404)

    message = notify.Message("t", "x", "https://p/review", "Open")
    await notify.send("slack", SLACK, message, httpx.MockTransport(chat))
    assert json.loads(seen[0].content)["text"].startswith("t (")
    with pytest.raises(httpx.HTTPStatusError, match="slack answered 404"):
        await notify.send("slack", SLACK, message, httpx.MockTransport(chat))
    with pytest.raises(notify.NotifyError):
        await notify.send("slack", "https://evil.test/x", message)


# -- from the engine ---------------------------------------------------------------------


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


async def test_a_run_waiting_for_review_messages_the_team_once(
    repo: Repository, repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, notify.Message]] = []

    async def fake_send(
        kind: str, url: str, message: notify.Message, transport: object = None
    ) -> None:
        sent.append((url, message))

    monkeypatch.setattr(notify, "send", fake_send)
    settings = Settings(_env_file=None, session_secret=SecretStr("s" * 48),
                        public_url="https://p.example")  # fmt: skip
    with tenancy.system():
        await Accounts(repo).set_notify(
            tenancy.DEFAULT_ORG, "slack", seal(settings, SLACK, org_id=tenancy.DEFAULT_ORG)
        )
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    api_only = {"cases": [c for c in PLAN["cases"] if c["type"] == "api"]}
    run_id = await new_run(repo, registry)
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM([api_only, *[author] * 20]),
                             FakeSandbox(failing={"test_tc001_x"}))  # fmt: skip
    engine.settings = settings
    run = await engine.drive(run_id)
    assert run.state == RunState.AWAITING_APPROVAL
    assert len(sent) == 1
    assert sent[0][0] == SLACK
    assert sent[0][1].title.startswith("1 bug report(s) wait for review")
    await engine.drive(run_id)  # nothing changed: no second message
    assert len(sent) == 1

    async def broken(*args: object, **kwargs: object) -> None:
        raise httpx.ConnectTimeout("no egress")

    monkeypatch.setattr(notify, "send", broken)
    other = await new_run(repo, registry)
    engine.llm_factory = ScriptedLLM([api_only, *[author] * 20])
    finished = await engine.drive(other)
    assert finished.state == RunState.COMPLETED  # a known bug; the message failed, the run did not
    assert "notify_failed" in [e.kind for e in await repo.events(other)]


# -- the settings page -------------------------------------------------------------------


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        app.settings.session_secret = SecretStr("s" * 48)
        yield app


async def test_an_owner_connects_slack_and_turns_it_off(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        page = await client.get("/settings/notifications")
        assert "Microsoft Teams" in page.text
        bad = await client.post("/settings/notifications",
                                data={"kind": "slack", "url": "https://evil.test/x"}, headers=SAME)  # fmt: skip
        assert bad.status_code == 400
        assert "hooks.slack.com" in bad.text
        saved = await client.post("/settings/notifications",
                                  data={"kind": "slack", "url": SLACK}, headers=SAME)  # fmt: skip
        assert "Runs will message your Slack channel" in saved.text
        assert "xyz" not in saved.text  # the address is never shown back
        off = await client.post("/settings/notifications", data={"kind": "none"}, headers=SAME)
        assert "Messages turned off" in off.text


async def test_the_test_message_goes_to_the_stored_webhook(
    state: App, idp: FakeIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    async def fake_send(
        kind: str, url: str, message: notify.Message, transport: object = None
    ) -> None:
        sent.append(url)

    monkeypatch.setattr(notify, "send", fake_send)
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        page = await client.post("/settings/notifications",
                                 data={"kind": "teams", "url": TEAMS, "test": "true"},
                                 headers=SAME)  # fmt: skip
    assert "a test message was sent" in page.text
    assert sent == [TEAMS]
