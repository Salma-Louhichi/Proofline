from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conftest import Headers


def add(client: TestClient, who: Headers, product_id: int, quantity: int) -> dict[str, object]:
    r = client.post(
        "/api/cart/items", json={"product_id": product_id, "quantity": quantity}, headers=who
    )
    assert r.status_code == 201, r.text
    body: dict[str, object] = r.json()
    return body


def test_cart_requires_login(client: TestClient) -> None:
    assert client.get("/api/cart").status_code == 401


def test_subtotal_counts_quantities(client: TestClient, alice: Headers) -> None:
    add(client, alice, 1, 2)  # 2 x 3450
    cart = add(client, alice, 4, 3)  # 3 x 899
    assert cart["subtotal_cents"] == 2 * 3450 + 3 * 899
    assert cart["total_cents"] == cart["subtotal_cents"]


def test_adding_same_product_twice_increases_quantity(client: TestClient, alice: Headers) -> None:
    add(client, alice, 1, 2)
    cart = add(client, alice, 1, 3)
    assert cart["items"] == [
        {
            "product_id": 1,
            "name": "The Pragmatic Tester",
            "unit_price_cents": 3450,
            "quantity": 5,
            "line_total_cents": 17250,
        }
    ]


@pytest.mark.parametrize("quantity", [0, -1, 11])
def test_quantity_out_of_range_is_rejected(
    client: TestClient, alice: Headers, quantity: int
) -> None:
    r = client.post("/api/cart/items", json={"product_id": 1, "quantity": quantity}, headers=alice)
    assert r.status_code == 422
    assert client.get("/api/cart", headers=alice).json()["items"] == []


def test_more_than_10_per_line_is_a_conflict(client: TestClient, alice: Headers) -> None:
    add(client, alice, 4, 8)
    r = client.post("/api/cart/items", json={"product_id": 4, "quantity": 3}, headers=alice)
    assert r.status_code == 409


def test_cannot_add_more_than_stock(client: TestClient, alice: Headers) -> None:
    r = client.post("/api/cart/items", json={"product_id": 8, "quantity": 4}, headers=alice)
    assert r.status_code == 409


def test_unknown_product_in_cart_is_404(client: TestClient, alice: Headers) -> None:
    r = client.post("/api/cart/items", json={"product_id": 999, "quantity": 1}, headers=alice)
    assert r.status_code == 404


def test_update_and_remove_items(client: TestClient, alice: Headers) -> None:
    add(client, alice, 1, 1)
    r = client.patch("/api/cart/items/1", json={"quantity": 4}, headers=alice)
    assert r.json()["items"][0]["quantity"] == 4
    r = client.delete("/api/cart/items/1", headers=alice)
    assert r.json()["items"] == []
    assert client.delete("/api/cart/items/1", headers=alice).status_code == 404


def test_carts_are_per_user(client: TestClient, alice: Headers, bob: Headers) -> None:
    add(client, alice, 1, 1)
    assert client.get("/api/cart", headers=bob).json()["items"] == []


def test_discount_is_ten_percent_of_subtotal(client: TestClient, alice: Headers) -> None:
    add(client, alice, 1, 2)  # 6900
    r = client.post("/api/cart/discount", json={"code": "save10"}, headers=alice)
    cart = r.json()
    assert cart["discount_code"] == "SAVE10"
    assert cart["discount_cents"] == 690
    assert cart["total_cents"] == 6210


def test_discount_rounds_half_up_to_the_cent(client: TestClient, alice: Headers) -> None:
    add(client, alice, 3, 1)  # 1999 -> 10% is 199.9 cents
    cart = client.post("/api/cart/discount", json={"code": "SAVE10"}, headers=alice).json()
    assert cart["discount_cents"] == 200
    assert cart["total_cents"] == 1799


def test_unknown_discount_code_is_rejected(client: TestClient, alice: Headers) -> None:
    r = client.post("/api/cart/discount", json={"code": "FREE"}, headers=alice)
    assert r.status_code == 422
    assert r.json() == {"detail": "unknown discount code"}


def test_remove_discount(client: TestClient, alice: Headers) -> None:
    add(client, alice, 1, 1)
    client.post("/api/cart/discount", json={"code": "SAVE10"}, headers=alice)
    cart = client.delete("/api/cart/discount", headers=alice).json()
    assert cart["discount_cents"] == 0
    assert cart["total_cents"] == 3450
