from __future__ import annotations

from fastapi.testclient import TestClient


def test_health(client: TestClient) -> None:
    assert client.get("/api/health").json()["status"] == "ok"


def test_list_is_paginated_and_ordered_by_id(client: TestClient) -> None:
    r = client.get("/api/products", params={"page": 2, "page_size": 5})
    body = r.json()
    assert body["total"] == 12
    assert [p["id"] for p in body["items"]] == [6, 7, 8, 9, 10]


def test_page_size_above_50_is_rejected(client: TestClient) -> None:
    assert client.get("/api/products", params={"page_size": 51}).status_code == 422


def test_filter_by_category(client: TestClient) -> None:
    body = client.get("/api/products", params={"category": "Kitchen"}).json()
    assert body["total"] == 4
    assert {p["category"] for p in body["items"]} == {"kitchen"}


def test_search_is_case_insensitive(client: TestClient) -> None:
    body = client.get("/api/products", params={"q": "ASYNC"}).json()
    assert [p["name"] for p in body["items"]] == ["Async in Practice"]


def test_product_details(client: TestClient) -> None:
    r = client.get("/api/products/3")
    assert r.status_code == 200
    assert r.json()["price_cents"] == 1999


def test_unknown_product_is_404(client: TestClient) -> None:
    r = client.get("/api/products/999")
    assert r.status_code == 404
    assert r.json() == {"detail": "product not found"}
