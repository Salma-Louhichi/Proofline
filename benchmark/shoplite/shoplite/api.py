"""ShopLite REST API (mounted under ``/api``)."""

from __future__ import annotations

from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from shoplite import __version__, schemas
from shoplite.domain import AuthError, Shop, User

_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": schemas.ErrorOut, "description": text}
    for code, text in {
        401: "Missing or invalid bearer token.",
        403: "The user does not have the required role.",
        404: "The resource does not exist (or belongs to another user).",
        409: "The request conflicts with the current state (stock, limits, order status).",
    }.items()
}

_bearer = HTTPBearer(auto_error=False, description="Token from POST /api/auth/login.")


def get_shop(request: Request) -> Shop:
    return cast("Shop", request.app.state.shop)


ShopDep = Annotated[Shop, Depends(get_shop)]


def current_user(
    shop: ShopDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if credentials is None:
        raise AuthError("not authenticated")
    return shop.user_for_token(credentials.credentials)


UserDep = Annotated[User, Depends(current_user)]

router = APIRouter(prefix="/api")


@router.get("/health", tags=["system"])
def health() -> schemas.HealthOut:
    return schemas.HealthOut(version=__version__)


# -- auth -----------------------------------------------------------------


@router.post(
    "/auth/register",
    tags=["auth"],
    status_code=status.HTTP_201_CREATED,
    responses={409: _ERRORS[409]},
)
def register(body: schemas.RegisterIn, shop: ShopDep) -> schemas.UserOut:
    """Create a customer account. Emails are case-insensitive and must be unique."""
    return schemas.UserOut.of(shop.register(body.email, body.password))


@router.post("/auth/login", tags=["auth"], responses={401: _ERRORS[401]})
def login(body: schemas.LoginIn, shop: ShopDep) -> schemas.TokenOut:
    """Exchange email and password for a bearer token."""
    return schemas.TokenOut(access_token=shop.login(body.email, body.password))


@router.get("/auth/me", tags=["auth"], responses={401: _ERRORS[401]})
def me(user: UserDep) -> schemas.UserOut:
    return schemas.UserOut.of(user)


# -- catalogue ------------------------------------------------------------


@router.get("/products", tags=["catalogue"])
def list_products(
    shop: ShopDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 10,
    category: Annotated[str | None, Query(max_length=50)] = None,
    q: Annotated[
        str | None, Query(max_length=100, description="Case-insensitive name search.")
    ] = None,
) -> schemas.ProductPage:
    """List products ordered by id, with optional category filter and name search."""
    items, total = shop.list_products(page=page, page_size=page_size, category=category, query=q)
    return schemas.ProductPage(
        items=[schemas.ProductOut.of(p) for p in items], total=total, page=page, page_size=page_size
    )


@router.get("/products/{product_id}", tags=["catalogue"], responses={404: _ERRORS[404]})
def get_product(product_id: int, shop: ShopDep) -> schemas.ProductOut:
    return schemas.ProductOut.of(shop.get_product(product_id))


@router.post(
    "/products",
    tags=["admin"],
    status_code=status.HTTP_201_CREATED,
    responses={401: _ERRORS[401], 403: _ERRORS[403]},
)
def create_product(body: schemas.ProductCreate, shop: ShopDep, user: UserDep) -> schemas.ProductOut:
    """Add a product to the catalogue. Admins only."""
    return schemas.ProductOut.of(shop.create_product(user, **body.model_dump()))


@router.patch(
    "/products/{product_id}",
    tags=["admin"],
    responses={401: _ERRORS[401], 403: _ERRORS[403], 404: _ERRORS[404]},
)
def update_product(
    product_id: int, body: schemas.ProductUpdate, shop: ShopDep, user: UserDep
) -> schemas.ProductOut:
    """Change a product's fields. Admins only. Omitted fields are left unchanged."""
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    return schemas.ProductOut.of(shop.update_product(user, product_id, **changes))


# -- cart -----------------------------------------------------------------


@router.get("/cart", tags=["cart"], responses={401: _ERRORS[401]})
def get_cart(shop: ShopDep, user: UserDep) -> schemas.CartOut:
    return schemas.CartOut.of(shop.cart(user))


@router.post(
    "/cart/items",
    tags=["cart"],
    status_code=status.HTTP_201_CREATED,
    responses={401: _ERRORS[401], 404: _ERRORS[404], 409: _ERRORS[409]},
)
def add_cart_item(body: schemas.CartItemIn, shop: ShopDep, user: UserDep) -> schemas.CartOut:
    """Add units of a product. Adding a product already in the cart increases its quantity."""
    return schemas.CartOut.of(shop.add_to_cart(user, body.product_id, body.quantity))


@router.patch(
    "/cart/items/{product_id}",
    tags=["cart"],
    responses={401: _ERRORS[401], 404: _ERRORS[404], 409: _ERRORS[409]},
)
def update_cart_item(
    product_id: int, body: schemas.CartItemUpdate, shop: ShopDep, user: UserDep
) -> schemas.CartOut:
    return schemas.CartOut.of(shop.set_quantity(user, product_id, body.quantity))


@router.delete(
    "/cart/items/{product_id}", tags=["cart"], responses={401: _ERRORS[401], 404: _ERRORS[404]}
)
def remove_cart_item(product_id: int, shop: ShopDep, user: UserDep) -> schemas.CartOut:
    return schemas.CartOut.of(shop.remove_from_cart(user, product_id))


@router.post("/cart/discount", tags=["cart"], responses={401: _ERRORS[401]})
def apply_discount(body: schemas.DiscountIn, shop: ShopDep, user: UserDep) -> schemas.CartOut:
    """Apply a discount code (case-insensitive). An unknown code returns 422."""
    return schemas.CartOut.of(shop.apply_discount(user, body.code))


@router.delete("/cart/discount", tags=["cart"], responses={401: _ERRORS[401]})
def remove_discount(shop: ShopDep, user: UserDep) -> schemas.CartOut:
    return schemas.CartOut.of(shop.remove_discount(user))


# -- orders ---------------------------------------------------------------


@router.post(
    "/orders",
    tags=["orders"],
    status_code=status.HTTP_201_CREATED,
    responses={401: _ERRORS[401], 409: _ERRORS[409]},
)
def checkout(shop: ShopDep, user: UserDep) -> schemas.OrderOut:
    """Place an order from the current cart, reserve the stock and empty the cart."""
    return schemas.OrderOut.of(shop.checkout(user))


@router.get("/orders", tags=["orders"], responses={401: _ERRORS[401]})
def list_orders(shop: ShopDep, user: UserDep) -> list[schemas.OrderOut]:
    """The current user's orders, newest first."""
    return [schemas.OrderOut.of(o) for o in shop.list_orders(user)]


@router.get("/orders/{order_id}", tags=["orders"], responses={401: _ERRORS[401], 404: _ERRORS[404]})
def get_order(order_id: int, shop: ShopDep, user: UserDep) -> schemas.OrderOut:
    return schemas.OrderOut.of(shop.get_order(user, order_id))


@router.post(
    "/orders/{order_id}/cancel",
    tags=["orders"],
    responses={401: _ERRORS[401], 404: _ERRORS[404], 409: _ERRORS[409]},
)
def cancel_order(order_id: int, shop: ShopDep, user: UserDep) -> schemas.OrderOut:
    """Cancel a pending order and return its items to stock."""
    return schemas.OrderOut.of(shop.cancel_order(user, order_id))


# -- test support (only mounted when SHOPLITE_TEST_MODE=1) -----------------

test_router = APIRouter(prefix="/api/test", tags=["test support"])


@test_router.post("/reset", status_code=status.HTTP_204_NO_CONTENT)
def reset(request: Request) -> None:
    """Restore the seed data. Available only in test environments."""
    request.app.state.shop = Shop.seeded()
