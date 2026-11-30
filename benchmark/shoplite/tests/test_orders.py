from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from conftest import Headers


def buy(client: TestClient, who: Headers, product_id: int, quantity: int) -> dict[str, object]:
    client.post(
        "/api/cart/items", json={"product_id": product_id, "quantity": quantity}, headers=who
    )
    r = client.post("/api/orders", headers=who)
    assert r.status_code == 201, r.text
    body: dict[str, object] = r.json()
    return body


def stock(client: TestClient, product_id: int) -> int:
    value: int = client.get(f"/api/products/{product_id}").json()["stock"]
    return value


def test_checkout_with_empty_cart_is_rejected(client: TestClient, alice: Headers) -> None:
    r = client.post("/api/orders", headers=alice)
    assert r.status_code == 409
    assert r.json() == {"detail": "cart is empty"}
    assert client.get("/api/orders", headers=alice).json() == []


def test_checkout_creates_pending_order_and_empties_cart(
    client: TestClient, alice: Headers
) -> None:
    client.post("/api/cart/items", json={"product_id": 3, "quantity": 2}, headers=alice)
    client.post("/api/cart/discount", json={"code": "SAVE10"}, headers=alice)
    order = client.post("/api/orders", headers=alice).json()
    assert order["status"] == "pending"
    assert order["subtotal_cents"] == 3998
    assert order["discount_cents"] == 400
    assert order["total_cents"] == 3598
    cart = client.get("/api/cart", headers=alice).json()
    assert cart["items"] == []
    assert cart["discount_code"] is None


def test_checkout_decrements_stock(client: TestClient, alice: Headers) -> None:
    before = stock(client, 5)
    buy(client, alice, 5, 3)
    assert stock(client, 5) == before - 3


def test_checkout_fails_when_stock_ran_out(
    client: TestClient, alice: Headers, bob: Headers
) -> None:
    client.post("/api/cart/items", json={"product_id": 8, "quantity": 3}, headers=alice)
    buy(client, bob, 8, 2)
    r = client.post("/api/orders", headers=alice)
    assert r.status_code == 409
    assert stock(client, 8) == 1


def test_created_at_is_utc_now(client: TestClient, alice: Headers) -> None:
    order = buy(client, alice, 1, 1)
    created = datetime.fromisoformat(str(order["created_at"]))
    assert created.utcoffset() == timedelta(0)
    assert abs(datetime.now(UTC) - created) < timedelta(minutes=1)


def test_history_lists_only_own_orders_newest_first(
    client: TestClient, alice: Headers, bob: Headers
) -> None:
    first = buy(client, alice, 1, 1)
    buy(client, bob, 2, 1)
    second = buy(client, alice, 4, 1)
    ids = [o["id"] for o in client.get("/api/orders", headers=alice).json()]
    assert ids == [second["id"], first["id"]]


def test_cannot_read_someone_elses_order(
    client: TestClient, alice: Headers, bob: Headers
) -> None:
    order = buy(client, alice, 1, 1)
    assert client.get(f"/api/orders/{order['id']}", headers=bob).status_code == 404
    assert client.get(f"/api/orders/{order['id']}", headers=alice).status_code == 200


def test_cancel_restocks_and_only_once(client: TestClient, alice: Headers) -> None:
    before = stock(client, 6)
    order = buy(client, alice, 6, 2)
    r = client.post(f"/api/orders/{order['id']}/cancel", headers=alice)
    assert r.json()["status"] == "cancelled"
    assert stock(client, 6) == before
    again = client.post(f"/api/orders/{order['id']}/cancel", headers=alice)
    assert again.status_code == 409
    assert stock(client, 6) == before


def test_cannot_cancel_someone_elses_order(
    client: TestClient, alice: Headers, bob: Headers
) -> None:
    order = buy(client, alice, 1, 1)
    assert client.post(f"/api/orders/{order['id']}/cancel", headers=bob).status_code == 404
