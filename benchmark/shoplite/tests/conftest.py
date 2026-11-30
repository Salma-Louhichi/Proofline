from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from shoplite.app import create_app

Headers = dict[str, str]


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(test_mode=True)) as c:
        yield c


@pytest.fixture
def login(client: TestClient) -> Callable[[str, str], Headers]:
    def _login(email: str, password: str) -> Headers:
        r = client.post("/api/auth/login", json={"email": email, "password": password})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    return _login


@pytest.fixture
def alice(login: Callable[[str, str], Headers]) -> Headers:
    return login("alice@shoplite.test", "alice-pass-123")


@pytest.fixture
def bob(login: Callable[[str, str], Headers]) -> Headers:
    return login("bob@shoplite.test", "bob-pass-123")


@pytest.fixture
def admin(login: Callable[[str, str], Headers]) -> Headers:
    return login("admin@shoplite.test", "admin-pass-123")
