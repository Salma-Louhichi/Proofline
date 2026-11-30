from __future__ import annotations

from fastapi.testclient import TestClient

from conftest import Headers


def test_register_creates_customer(client: TestClient) -> None:
    r = client.post(
        "/api/auth/register", json={"email": "New@Example.com", "password": "longenough"}
    )
    assert r.status_code == 201
    assert r.json()["email"] == "new@example.com"
    assert r.json()["role"] == "customer"


def test_register_rejects_duplicate_email_case_insensitively(client: TestClient) -> None:
    r = client.post(
        "/api/auth/register", json={"email": "ALICE@shoplite.test", "password": "longenough"}
    )
    assert r.status_code == 409


def test_register_rejects_short_password(client: TestClient) -> None:
    r = client.post("/api/auth/register", json={"email": "c@example.com", "password": "short"})
    assert r.status_code == 422


def test_login_with_wrong_password_is_401(client: TestClient) -> None:
    r = client.post("/api/auth/login", json={"email": "alice@shoplite.test", "password": "nope"})
    assert r.status_code == 401
    assert r.json() == {"detail": "invalid credentials"}


def test_me_requires_token(client: TestClient) -> None:
    r = client.get("/api/auth/me")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


def test_me_returns_current_user(client: TestClient, alice: Headers) -> None:
    r = client.get("/api/auth/me", headers=alice)
    assert r.json()["email"] == "alice@shoplite.test"


def test_invalid_token_is_401(client: TestClient) -> None:
    r = client.get("/api/auth/me", headers={"Authorization": "Bearer not-a-token"})
    assert r.status_code == 401
