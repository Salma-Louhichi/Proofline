"""The public site: pricing, security, documentation, the DPA and demo requests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline import demo, mailer, tenancy, usage
from proofline.storage.models import DemoRequest
from proofline.wiring import App


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path) -> AsyncIterator[App]:
    demo._seen.clear()
    async with sso_app(tmp_path, repo_root, FakeIdP()) as app:
        app.settings.data_region = "the European Union: France Central (Paris)"
        yield app


@pytest.fixture
async def client(state: App) -> AsyncIterator[httpx.AsyncClient]:
    async with web_client(state) as c:
        yield c


async def test_the_public_pages_say_what_matters(client: httpx.AsyncClient) -> None:
    pricing = await client.get("/pricing")
    for plan in usage.PLANS.values():
        assert plan.name in pricing.text
    assert "$49" in pricing.text
    security = await client.get("/security")
    assert "row-level security" in security.text
    assert "France Central (Paris)" in security.text
    docs = await client.get("/documentation")
    assert "Salma-Louhichi/Proofline/action@main" in docs.text
    assert "${{ secrets.PROOFLINE_KEY }}" in docs.text
    assert "http://proofline/api/runs" in docs.text
    landing = await client.get("/")
    assert 'href="/pricing"' in landing.text
    assert 'href="/legal/dpa"' in landing.text
    for path in ("/pricing", "/security", "/documentation", "/demo", "/legal/dpa"):
        page = await client.get(path)
        assert page.status_code == 200, path
        assert 'name="robots" content="index, follow"' in page.text


async def test_a_demo_request_is_stored_and_sent(
    state: App, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, str]] = []

    async def deliver(settings: object, to: str, subject: str, body: str) -> None:
        sent.append((to, subject))

    monkeypatch.setattr(mailer, "send_text", deliver)
    state.settings.smtp_host, state.settings.smtp_from = "smtp.example.com", "x@example.com"
    state.settings.demo_notify_email = "sales@proofline.example"
    form = {"name": "Ada", "email": "ada@acme.test", "company": "Acme", "team_size": "6-20",
            "message": "Our checkout API", "plan": "team"}  # fmt: skip
    page = await client.post("/demo", data=form, headers=SAME)
    assert "Thank you, Ada" in page.text
    with tenancy.system():
        async with state.repo.session() as s:
            [saved] = list(await s.scalars(select(DemoRequest)))
    assert (saved.company, saved.email) == ("Acme", "ada@acme.test")
    assert saved.message.startswith("[plan: team]")
    assert sent == [("sales@proofline.example", "Demo request: Acme")]


async def test_bots_bad_input_and_floods_are_turned_away(
    state: App, client: httpx.AsyncClient
) -> None:
    form = {"name": "Ada", "email": "ada@acme.test", "company": "Acme"}
    bot = await client.post("/demo", data=form | {"website": "http://spam"}, headers=SAME)
    assert "Thank you" in bot.text  # nothing tells the bot it was caught
    bad = await client.post("/demo", data=form | {"email": "nope"}, headers=SAME)
    assert "Give your name, a work email" in bad.text
    cross_site = await client.post("/demo", data=form)
    assert cross_site.status_code == 403
    for _ in range(demo.PER_HOUR):
        await client.post("/demo", data=form, headers=SAME)
    flooded = await client.post("/demo", data=form, headers=SAME)
    assert "Too many requests" in flooded.text
    with tenancy.system():
        async with state.repo.session() as s:
            assert len(list(await s.scalars(select(DemoRequest)))) == demo.PER_HOUR


async def test_only_the_operator_reads_demo_requests(state: App, client: httpx.AsyncClient) -> None:
    form = {"name": "Ada", "email": "ada@acme.test", "company": "Acme & Co"}
    await client.post("/demo", data=form, headers=SAME)
    await client.post("/review/login", data={"name": "Op", "token": "root-token"}, headers=SAME)
    page = await client.get("/settings/demo-requests")
    assert "Acme &amp; Co" in page.text
    idp = FakeIdP()
    state.oidc._transport = httpx.MockTransport(idp.handler)  # type: ignore[union-attr]
    state.oidc._config = state.oidc._jwks = None  # type: ignore[union-attr]
    await new_org(client, idp, "owner@globex.test", "Globex")
    assert (await client.get("/settings/demo-requests")).status_code == 404
    assert "demo-requests" not in (await client.get("/settings/data")).text
