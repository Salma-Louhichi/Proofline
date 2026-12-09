"""Stripe billing: signed webhooks only, plans follow the subscription, events in
any order, and checkout links that say which organization pays."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from idp import FakeIdP, new_org, sso_app, web_client
from proofline import billing, tenancy
from proofline.config import Settings
from proofline.storage.models import Organization
from proofline.wiring import App

SECRET = "whsec_test"


def _sign(payload: bytes, secret: str = SECRET, at: float | None = None) -> str:
    stamp = int(at or time.time())
    mac = hmac.new(secret.encode(), f"{stamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={stamp},v1={mac}"


def test_only_a_fresh_signature_from_stripe_is_accepted() -> None:
    body = b'{"type": "ping"}'
    assert billing.verify(SECRET, body, _sign(body))["type"] == "ping"
    for header, message in [
        (_sign(body, "other"), "does not match"),
        (_sign(body, at=time.time() - 600), "too old"),
        ("v1=abc", "no timestamp"),
        (_sign(b"tampered"), "does not match"),
    ]:
        with pytest.raises(billing.BillingError, match=message):
            billing.verify(SECRET, body, header)


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        stripe_link_team="https://buy.stripe.com/team123",
        stripe_link_business="http://not-https.example/x",
        stripe_price_team="price_team",
        stripe_price_business="price_biz",
        stripe_portal_url="https://billing.stripe.com/p/login/abc",
        stripe_webhook_secret=SecretStr(SECRET),
    )


def test_checkout_links_carry_the_organization() -> None:
    org = Organization(id="org_acme", slug="acme", name="Acme")
    links = billing.links(_settings(), org)
    assert links["team"] == "https://buy.stripe.com/team123?client_reference_id=org_acme"
    assert "business" not in links  # only https links are offered
    assert links["portal"].startswith("https://billing.stripe.com/")


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        app.settings = _settings().model_copy(
            update={"api_token": app.settings.api_token,
                    "approval_private_key": app.settings.approval_private_key}
        )  # fmt: skip
        yield app


def _event(kind: str, obj: dict[str, Any]) -> dict[str, Any]:
    return {"type": kind, "data": {"object": obj}}


def _sub(status: str, price: str = "price_team", **more: Any) -> dict[str, Any]:
    return {"id": "sub_1", "customer": "cus_1", "status": status,
            "items": {"data": [{"price": {"id": price}}]}, **more}  # fmt: skip


async def _org(state: App, org_id: str) -> Organization:
    with tenancy.system():
        org = await state.accounts.get_org(org_id)
    assert org is not None
    return org


async def test_a_subscription_moves_the_plan_in_any_order(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        page = await client.get("/settings/usage")
        assert "client_reference_id=" in page.text
        assert "Manage the subscription" in page.text
    org = await _acme(state)
    early = _event("customer.subscription.created", _sub("active"))
    with pytest.raises(billing.BillingError) as exc:
        await billing.handle(state.accounts, state.settings, early)
    assert exc.value.status == 409  # Stripe retries once checkout's event is in

    checkout = _event("checkout.session.completed",
                      {"client_reference_id": org.id, "customer": "cus_1", "subscription": "sub_1"})  # fmt: skip
    await billing.handle(state.accounts, state.settings, checkout)
    await billing.handle(state.accounts, state.settings, early)  # the retry
    assert (await _org(state, org.id)).plan == "team"
    await billing.handle(state.accounts, state.settings, early)  # delivered twice: same result
    assert (await _org(state, org.id)).plan == "team"

    late = _event("customer.subscription.updated", _sub("past_due"))
    await billing.handle(state.accounts, state.settings, late)
    still = await _org(state, org.id)
    assert (still.plan, still.plan_status) == ("team", "past_due")  # grace while Stripe retries

    up = _event("customer.subscription.updated", _sub("active", price="price_biz"))
    await billing.handle(state.accounts, state.settings, up)
    assert (await _org(state, org.id)).plan == "business"

    gone = _event("customer.subscription.deleted", _sub("canceled"))
    await billing.handle(state.accounts, state.settings, gone)
    assert (await _org(state, org.id)).plan == "free"


async def _acme(state: App) -> Organization:
    with tenancy.system():
        async with state.repo.session() as s:
            org = await s.scalar(select(Organization).where(Organization.name == "Acme"))
    assert org is not None
    return org


async def test_an_event_without_ids_matches_no_organization(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
    nameless = _event("customer.subscription.updated", {"status": "active"})
    with pytest.raises(billing.BillingError):
        await billing.handle(state.accounts, state.settings, nameless)
    assert (await _acme(state)).plan == "free"
    stray = _event("checkout.session.completed", {"client_reference_id": "org_nobody"})
    assert "ignored" in await billing.handle(state.accounts, state.settings, stray)


async def test_the_webhook_accepts_only_signed_calls(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        org = await _acme(state)
        body = json.dumps(_event("checkout.session.completed",
                                 {"client_reference_id": org.id, "customer": "cus_9"})).encode()  # fmt: skip
        forged = await client.post("/billing/stripe/webhook", content=body,
                                   headers={"stripe-signature": _sign(body, "guess")})  # fmt: skip
        assert forged.status_code == 400
        signed = await client.post("/billing/stripe/webhook", content=body,
                                   headers={"stripe-signature": _sign(body)})  # fmt: skip
        assert signed.status_code == 200
        assert signed.json()["done"] == f"linked {org.id}"
        state.settings.stripe_webhook_secret = None
        off = await client.post("/billing/stripe/webhook", content=body,
                                headers={"stripe-signature": _sign(body)})  # fmt: skip
        assert off.status_code == 404
