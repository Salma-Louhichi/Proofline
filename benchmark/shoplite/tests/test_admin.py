from __future__ import annotations

from fastapi.testclient import TestClient

from conftest import Headers

NEW = {"name": "Test Mug", "category": "kitchen", "price_cents": 1200, "stock": 4}


def test_admin_creates_product(client: TestClient, admin: Headers) -> None:
    r = client.post("/api/products", json=NEW, headers=admin)
    assert r.status_code == 201
    assert client.get(f"/api/products/{r.json()['id']}").json()["name"] == "Test Mug"


def test_customer_cannot_create_product(client: TestClient, alice: Headers) -> None:
    r = client.post("/api/products", json=NEW, headers=alice)
    assert r.status_code == 403
    assert client.get("/api/products").json()["total"] == 12


def test_anonymous_cannot_create_product(client: TestClient) -> None:
    assert client.post("/api/products", json=NEW).status_code == 401


def test_admin_updates_price(client: TestClient, admin: Headers) -> None:
    r = client.patch("/api/products/1", json={"price_cents": 3000}, headers=admin)
    assert r.json()["price_cents"] == 3000
    assert r.json()["name"] == "The Pragmatic Tester"


def test_customer_cannot_update_product(client: TestClient, alice: Headers) -> None:
    assert client.patch("/api/products/1", json={"stock": 0}, headers=alice).status_code == 403


def test_invalid_price_is_rejected(client: TestClient, admin: Headers) -> None:
    bad = {**NEW, "price_cents": 0}
    assert client.post("/api/products", json=bad, headers=admin).status_code == 422


def test_reset_restores_seed_data(client: TestClient, admin: Headers) -> None:
    client.post("/api/products", json=NEW, headers=admin)
    assert client.post("/api/test/reset").status_code == 204
    assert client.get("/api/products").json()["total"] == 12
