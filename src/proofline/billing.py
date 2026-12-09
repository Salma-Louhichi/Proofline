"""Stripe billing without a call from Proofline to Stripe.

- Checkout: Stripe Payment Links (one per paid plan), opened with the
  organization's id as ``client_reference_id``.
- State: Stripe's webhook calls Proofline (inbound, so it works without
  internet egress). Each call is verified with the endpoint's signing secret
  (HMAC-SHA256 over the timestamp and the body, with a 5-minute tolerance), so
  it cannot be forged or replayed later.
- The plan follows the subscription's price; a cancelled or unpaid
  subscription returns the organization to Free. Events can arrive in any
  order and more than once: handling is idempotent, and a subscription event
  for a customer not linked yet is answered "retry later" (Stripe retries).
- Invoices, payment methods and cancelling: Stripe's customer portal (a link).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urlsplit

from sqlalchemy import or_, select

from proofline import audit, tenancy
from proofline.storage.models import Organization

if TYPE_CHECKING:
    from proofline.config import Settings
    from proofline.storage.accounts import Accounts

TOLERANCE_S = 300
_ACTIVE = {"active", "trialing"}
_ENDED = {"canceled", "unpaid", "incomplete_expired"}


class BillingError(Exception):
    """The webhook call is not from Stripe, or cannot be used (the message says why)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def links(settings: Settings, org: Organization) -> dict[str, str]:
    """Checkout links for the paid plans, and the customer portal, when configured."""
    found: dict[str, str] = {}
    for plan, url in (
        ("team", settings.stripe_link_team),
        ("business", settings.stripe_link_business),
    ):
        if url and urlsplit(url).scheme == "https":
            found[plan] = f"{url}?{urlencode({'client_reference_id': org.id})}"
    if settings.stripe_portal_url and urlsplit(settings.stripe_portal_url).scheme == "https":
        found["portal"] = settings.stripe_portal_url
    return found


def verify(secret: str, payload: bytes, header: str, now: float | None = None) -> dict[str, Any]:
    """Stripe's ``Stripe-Signature``: ``t=<unix>,v1=<hex hmac>[,v1=...]``."""
    parts: dict[str, list[str]] = {}
    for item in header.split(","):
        key, _, value = item.strip().partition("=")
        parts.setdefault(key, []).append(value)
    try:
        stamp = int(parts["t"][0])
    except (KeyError, ValueError) as exc:
        raise BillingError("no timestamp in the signature") from exc
    if abs((now or time.time()) - stamp) > TOLERANCE_S:
        raise BillingError("the signature is too old")
    expected = hmac.new(secret.encode(), f"{stamp}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, given) for given in parts.get("v1", [])):
        raise BillingError("the signature does not match")
    try:
        event: dict[str, Any] = json.loads(payload)
    except ValueError as exc:
        raise BillingError("the body is not JSON") from exc
    return event


def plan_for_price(settings: Settings, price_id: str | None) -> str | None:
    prices = {settings.stripe_price_team: "team", settings.stripe_price_business: "business"}
    return prices.get(price_id) if price_id else None


async def handle(accounts: Accounts, settings: Settings, event: dict[str, Any]) -> str:
    """Apply one Stripe event. Returns what was done, for the response and the logs."""
    kind = str(event.get("type", ""))
    data = (event.get("data") or {}).get("object") or {}
    with tenancy.system():
        if kind == "checkout.session.completed":
            org_id = data.get("client_reference_id")
            if not org_id or await accounts.get_org(str(org_id)) is None:
                return "ignored: no organization on the checkout"
            await accounts.set_plan(
                str(org_id),
                stripe_customer=data.get("customer"),
                stripe_subscription=data.get("subscription"),
            )
            return f"linked {org_id}"
        if kind.startswith("customer.subscription."):
            org = await _org_of(accounts, data)
            if org is None:
                # Checkout's event has not arrived yet: Stripe retries non-2xx answers.
                raise BillingError("no organization for this customer yet", status=409)
            status = str(data.get("status", ""))
            items = ((data.get("items") or {}).get("data")) or []
            price = ((items[0] if items else {}).get("price") or {}).get("id")
            plan = plan_for_price(settings, price)
            if kind.endswith(".deleted") or status in _ENDED:
                await accounts.set_plan(org.id, plan="free", plan_status=status or "canceled")
                await audit.record(accounts.repo, org.id, "Stripe", "plan_changed", "free",
                                   before=org.plan, status=status or "canceled")  # fmt: skip
                return f"{org.id} back to free"
            fields: dict[str, Any] = {"plan_status": status, "stripe_subscription": data.get("id")}
            if plan and status in _ACTIVE:
                fields["plan"] = plan
            await accounts.set_plan(org.id, **fields)
            after = fields.get("plan", org.plan)
            if after != org.plan or status != org.plan_status:
                await audit.record(accounts.repo, org.id, "Stripe", "plan_changed", after,
                                   before=org.plan, status=status)  # fmt: skip
            return f"{org.id} {after} ({status})"
    return f"ignored: {kind}"


async def _org_of(accounts: Accounts, subscription: dict[str, Any]) -> Organization | None:
    # Only ids that are present: comparing with None would match every unlinked org.
    conditions = []
    if subscription.get("customer"):
        conditions.append(Organization.stripe_customer == str(subscription["customer"]))
    if subscription.get("id"):
        conditions.append(Organization.stripe_subscription == str(subscription["id"]))
    if not conditions:
        return None
    async with accounts.repo.session() as s:
        found: Organization | None = await s.scalar(select(Organization).where(or_(*conditions)))
        return found
