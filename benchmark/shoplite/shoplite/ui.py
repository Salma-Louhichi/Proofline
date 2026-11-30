"""Server-rendered web UI. It calls the same domain layer as the REST API."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from shoplite.api import ShopDep  # noqa: TC001 (FastAPI resolves it at runtime)
from shoplite.domain import AuthError, ShopError, User
from shoplite.money import format_cents

SESSION_COOKIE = "shoplite_session"
_NOTICES = {
    "added": "Added to cart.",
    "removed": "Removed from cart.",
    "cancelled": "Order cancelled.",
    "registered": "Account created. You can log in now.",
}

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["money"] = format_cents

router = APIRouter(include_in_schema=False)


def _session_user(request: Request, shop: ShopDep) -> User | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        return shop.user_for_token(token)
    except AuthError:
        return None


def _render(
    request: Request,
    template: str,
    user: User | None,
    status_code: int = 200,
    **context: Any,
) -> HTMLResponse:
    notice = _NOTICES.get(request.query_params.get("notice", ""))
    return templates.TemplateResponse(
        request,
        template,
        {"user": user, "notice": notice, **context},
        status_code=status_code,
    )


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


@router.get("/", response_class=HTMLResponse)
def catalogue(request: Request, shop: ShopDep, q: str = "", category: str = "") -> Response:
    products, total = shop.list_products(
        page=1, page_size=50, category=category or None, query=q or None
    )
    return _render(
        request,
        "catalogue.html",
        _session_user(request, shop),
        products=products,
        total=total,
        q=q,
        category=category,
        categories=shop.categories(),
    )


@router.get("/products/{product_id}", response_class=HTMLResponse)
def product_page(request: Request, product_id: int, shop: ShopDep) -> Response:
    user = _session_user(request, shop)
    try:
        product = shop.get_product(product_id)
    except ShopError as exc:
        return _render(request, "error.html", user, exc.status_code, message="Product not found.")
    return _render(request, "product.html", user, product=product)


# -- account --------------------------------------------------------------


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request, shop: ShopDep) -> Response:
    return _render(request, "login.html", _session_user(request, shop))


@router.post("/login")
def login(
    request: Request,
    shop: ShopDep,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
) -> Response:
    try:
        token = shop.login(email, password)
    except AuthError:
        return _render(
            request, "login.html", None, 401, error="Invalid email or password.", email=email
        )
    response = _see_other("/")
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax")
    return response


@router.post("/logout")
def logout(request: Request, shop: ShopDep) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        shop.logout(token)
    response = _see_other("/")
    response.delete_cookie(SESSION_COOKIE)
    return response


@router.get("/register", response_class=HTMLResponse)
def register_form(request: Request, shop: ShopDep) -> Response:
    return _render(request, "register.html", _session_user(request, shop))


@router.post("/register")
def register(
    request: Request,
    shop: ShopDep,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
) -> Response:
    try:
        shop.register(email, password)
    except ShopError as exc:
        message = {
            409: "An account with this email already exists.",
            422: "Password must be at least 8 characters.",
        }.get(exc.status_code, exc.detail)
        return _render(request, "register.html", None, exc.status_code, error=message, email=email)
    return _see_other("/login?notice=registered")


# -- cart and orders --------------------------------------------------------


@router.post("/cart/add")
def add_to_cart(
    request: Request,
    shop: ShopDep,
    product_id: Annotated[int, Form()],
    quantity: Annotated[int, Form()] = 1,
) -> Response:
    user = _session_user(request, shop)
    if user is None:
        return _see_other("/login")
    try:
        shop.add_to_cart(user, product_id, quantity)
    except ShopError as exc:
        try:
            product = shop.get_product(product_id)
        except ShopError:
            return _render(request, "error.html", user, 404, message="Product not found.")
        return _render(
            request, "product.html", user, exc.status_code, product=product, error=exc.detail
        )
    return _see_other("/cart?notice=added")


@router.get("/cart", response_class=HTMLResponse)
def cart_page(request: Request, shop: ShopDep) -> Response:
    user = _session_user(request, shop)
    if user is None:
        return _see_other("/login")
    return _render(request, "cart.html", user, cart=shop.cart(user))


@router.post("/cart/items/{product_id}/remove")
def remove_from_cart(request: Request, product_id: int, shop: ShopDep) -> Response:
    user = _session_user(request, shop)
    if user is None:
        return _see_other("/login")
    with contextlib.suppress(ShopError):
        shop.remove_from_cart(user, product_id)
    return _see_other("/cart?notice=removed")


@router.post("/cart/discount")
def apply_discount(request: Request, shop: ShopDep, code: Annotated[str, Form()]) -> Response:
    user = _session_user(request, shop)
    if user is None:
        return _see_other("/login")
    try:
        shop.apply_discount(user, code)
    except ShopError:
        return _render(
            request, "cart.html", user, 422, cart=shop.cart(user), error="Unknown discount code."
        )
    return _see_other("/cart")


@router.post("/checkout")
def checkout(request: Request, shop: ShopDep) -> Response:
    user = _session_user(request, shop)
    if user is None:
        return _see_other("/login")
    try:
        order = shop.checkout(user)
    except ShopError as exc:
        return _render(
            request, "cart.html", user, exc.status_code, cart=shop.cart(user), error=exc.detail
        )
    return _see_other(f"/orders?placed={order.id}")


@router.get("/orders", response_class=HTMLResponse)
def orders_page(request: Request, shop: ShopDep, placed: int | None = None) -> Response:
    user = _session_user(request, shop)
    if user is None:
        return _see_other("/login")
    return _render(request, "orders.html", user, orders=shop.list_orders(user), placed=placed)


@router.post("/orders/{order_id}/cancel")
def cancel_order(request: Request, order_id: int, shop: ShopDep) -> Response:
    user = _session_user(request, shop)
    if user is None:
        return _see_other("/login")
    try:
        shop.cancel_order(user, order_id)
    except ShopError as exc:
        return _render(
            request,
            "orders.html",
            user,
            exc.status_code,
            orders=shop.list_orders(user),
            error=exc.detail,
        )
    return _see_other("/orders?notice=cancelled")
