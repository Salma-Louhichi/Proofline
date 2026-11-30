"""Hand-written Playwright tests, used to check browser tests in the sandbox.

The ``page`` fixture comes from pytest-playwright; its base URL is the target.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect


def test_wrong_password_message(page: Page) -> None:
    page.goto("/login")
    page.get_by_label("Email").fill("alice@shoplite.test")
    page.get_by_label("Password").fill("wrong")
    page.get_by_role("button", name="Log in").click()
    expect(page.get_by_role("alert")).to_have_text("Invalid email or password.")


def test_place_order_disabled_when_empty(page: Page) -> None:
    page.goto("/login")
    page.get_by_label("Email").fill("bob@shoplite.test")
    page.get_by_label("Password").fill("bob-pass-123")
    page.get_by_role("button", name="Log in").click()
    page.goto("/cart")
    expect(page.get_by_role("button", name="Place order")).to_be_disabled()


def test_external_site_blocked(page: Page) -> None:
    with pytest.raises(Exception, match="ERR_"):
        page.goto("https://example.com", timeout=5000)
