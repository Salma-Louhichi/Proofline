from __future__ import annotations

from fastapi.testclient import TestClient

from shoplite.app import create_app


def ui_login(client: TestClient, email: str = "alice@shoplite.test") -> None:
    password = email.split("@")[0] + "-pass-123"
    r = client.post("/login", data={"email": email, "password": password}, follow_redirects=False)
    assert r.status_code == 303


def test_catalogue_page_lists_products(client: TestClient) -> None:
    html = client.get("/").text
    assert "12 products" in html
    assert "Async in Practice" in html


def test_search_from_the_page(client: TestClient) -> None:
    html = client.get("/", params={"q": "kettle"}).text
    assert "1 product<" in html
    assert "Pour-Over Kettle" in html


def test_wrong_password_shows_message(client: TestClient) -> None:
    r = client.post("/login", data={"email": "alice@shoplite.test", "password": "bad"})
    assert r.status_code == 401
    assert "Invalid email or password." in r.text


def test_cart_redirects_anonymous_users_to_login(client: TestClient) -> None:
    r = client.get("/cart", follow_redirects=False)
    assert r.headers["location"] == "/login"


def test_add_to_cart_and_place_order(client: TestClient) -> None:
    ui_login(client)
    r = client.post("/cart/add", data={"product_id": 3, "quantity": 2})
    assert "Added to cart." in r.text
    assert "$39.98" in r.text
    r = client.post("/cart/discount", data={"code": "SAVE10"})
    assert "$35.98" in r.text
    r = client.post("/checkout")
    assert "Order #1 placed." in r.text
    assert "Cancel order #1" in r.text


def test_place_order_button_disabled_for_empty_cart(client: TestClient) -> None:
    ui_login(client)
    html = client.get("/cart").text
    assert '<button type="submit" class="primary" disabled>Place order</button>' in html


def test_unknown_discount_code_message(client: TestClient) -> None:
    ui_login(client)
    r = client.post("/cart/discount", data={"code": "NOPE"})
    assert r.status_code == 422
    assert "Unknown discount code." in r.text


def test_unknown_product_page_is_404(client: TestClient) -> None:
    r = client.get("/products/999")
    assert r.status_code == 404
    assert "Product not found." in r.text


def test_register_then_login(client: TestClient) -> None:
    r = client.post("/register", data={"email": "carol@example.com", "password": "carol-pass"})
    assert "Account created." in r.text
    ui_login_r = client.post(
        "/login",
        data={"email": "carol@example.com", "password": "carol-pass"},
        follow_redirects=False,
    )
    assert ui_login_r.status_code == 303


def test_test_routes_absent_outside_test_mode() -> None:
    with TestClient(create_app(test_mode=False)) as c:
        assert c.post("/api/test/reset").status_code in {404, 405}
