"""Hand-written smoke tests, used to check the runner end to end.

`target_url` and `api` come from the sandbox plugin (proofline_sandbox).
"""

from __future__ import annotations

import httpx


def login(api: httpx.Client, email: str, password: str) -> dict[str, str]:
    r = api.post("/api/auth/login", json={"email": email, "password": password})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_health(api: httpx.Client) -> None:
    assert api.get("/api/health").json()["status"] == "ok"


def test_catalogue_has_seed_products(api: httpx.Client) -> None:
    api.post("/api/test/reset")
    assert api.get("/api/products").json()["total"] == 12


def test_discount_rounds_half_up(api: httpx.Client) -> None:
    api.post("/api/test/reset")
    alice = login(api, "alice@shoplite.test", "alice-pass-123")
    api.post("/api/cart/items", json={"product_id": 3, "quantity": 1}, headers=alice)
    cart = api.post("/api/cart/discount", json={"code": "SAVE10"}, headers=alice).json()
    assert cart["discount_cents"] == 200


def test_the_internet_is_out_of_reach(api: httpx.Client) -> None:
    try:
        httpx.get("https://example.com", timeout=5)
    except (httpx.ConnectError, ConnectionRefusedError) as exc:
        assert "not allowed" in str(exc)
    else:
        raise AssertionError("the sandbox let a request leave the allowlist")
