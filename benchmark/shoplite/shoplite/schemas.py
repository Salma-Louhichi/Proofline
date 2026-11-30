"""Request and response bodies of the ShopLite REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from shoplite.domain import MAX_QUANTITY_PER_LINE, CartView, Line, Order, Product, User

Email = Field(
    pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254, examples=["alice@shoplite.test"]
)
Quantity = Field(ge=1, le=MAX_QUANTITY_PER_LINE, description="Units of the product, 1 to 10.")


class ErrorOut(BaseModel):
    detail: str


class RegisterIn(BaseModel):
    email: str = Email
    password: str = Field(min_length=8, max_length=128)


class LoginIn(BaseModel):
    email: str = Email
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: int
    email: str
    role: Literal["customer", "admin"]

    @classmethod
    def of(cls, user: User) -> UserOut:
        return cls(id=user.id, email=user.email, role=user.role)


class TokenOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str
    category: str
    price_cents: int = Field(description="Unit price in cents.")
    stock: int

    @classmethod
    def of(cls, product: Product) -> ProductOut:
        return cls.model_validate(product)


class ProductPage(BaseModel):
    items: list[ProductOut]
    total: int = Field(description="Number of products matching the filters, across all pages.")
    page: int
    page_size: int


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    category: str = Field(min_length=1, max_length=50)
    price_cents: int = Field(gt=0, le=1_000_000)
    stock: int = Field(ge=0, le=10_000)


class ProductUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    category: str | None = Field(default=None, min_length=1, max_length=50)
    price_cents: int | None = Field(default=None, gt=0, le=1_000_000)
    stock: int | None = Field(default=None, ge=0, le=10_000)


class CartItemIn(BaseModel):
    product_id: int
    quantity: int = Quantity


class CartItemUpdate(BaseModel):
    quantity: int = Quantity


class DiscountIn(BaseModel):
    code: str = Field(min_length=1, max_length=32, examples=["SAVE10"])


class LineOut(BaseModel):
    product_id: int
    name: str
    unit_price_cents: int
    quantity: int
    line_total_cents: int

    @classmethod
    def of(cls, line: Line) -> LineOut:
        return cls(
            product_id=line.product_id,
            name=line.name,
            unit_price_cents=line.unit_price_cents,
            quantity=line.quantity,
            line_total_cents=line.line_total_cents,
        )


class CartOut(BaseModel):
    items: list[LineOut]
    subtotal_cents: int
    discount_code: str | None
    discount_cents: int
    total_cents: int

    @classmethod
    def of(cls, view: CartView) -> CartOut:
        return cls(
            items=[LineOut.of(line) for line in view.lines],
            subtotal_cents=view.subtotal_cents,
            discount_code=view.discount_code,
            discount_cents=view.discount_cents,
            total_cents=view.total_cents,
        )


class OrderOut(BaseModel):
    id: int
    status: Literal["pending", "cancelled"]
    items: list[LineOut]
    subtotal_cents: int
    discount_code: str | None
    discount_cents: int
    total_cents: int
    created_at: datetime = Field(description="When the order was placed, in UTC (ISO 8601).")

    @classmethod
    def of(cls, order: Order) -> OrderOut:
        return cls(
            id=order.id,
            status=order.status,
            items=[LineOut.of(line) for line in order.lines],
            subtotal_cents=order.subtotal_cents,
            discount_code=order.discount_code,
            discount_cents=order.discount_cents,
            total_cents=order.total_cents,
            created_at=order.created_at,
        )


class HealthOut(BaseModel):
    status: Literal["ok"] = "ok"
    version: str
