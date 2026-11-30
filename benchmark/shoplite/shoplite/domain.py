"""ShopLite business rules.

All state lives in memory and is guarded by one lock, which keeps the app
deterministic and easy to reset between benchmark runs. Money is always an
integer number of cents.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from shoplite.money import percent_of

Role = Literal["customer", "admin"]
OrderStatus = Literal["pending", "cancelled"]

MAX_QUANTITY_PER_LINE = 10
DISCOUNT_CODES: dict[str, int] = {"SAVE10": 10}
_PBKDF2_ITERATIONS = 20_000


class ShopError(Exception):
    """Base class for errors the API turns into HTTP responses."""

    status_code = 400

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class AuthError(ShopError):
    status_code = 401


class ForbiddenError(ShopError):
    status_code = 403


class NotFoundError(ShopError):
    status_code = 404


class ConflictError(ShopError):
    status_code = 409


class InvalidError(ShopError):
    status_code = 422


@dataclass
class User:
    id: int
    email: str
    salt: bytes
    password_hash: bytes
    role: Role = "customer"


@dataclass
class Product:
    id: int
    name: str
    description: str
    category: str
    price_cents: int
    stock: int


@dataclass(frozen=True)
class Line:
    product_id: int
    name: str
    unit_price_cents: int
    quantity: int

    @property
    def line_total_cents(self) -> int:
        return self.unit_price_cents * self.quantity


@dataclass(frozen=True)
class CartView:
    lines: list[Line]
    subtotal_cents: int
    discount_code: str | None
    discount_cents: int
    total_cents: int


@dataclass
class Cart:
    quantities: dict[int, int] = field(default_factory=dict)
    discount_code: str | None = None


@dataclass
class Order:
    id: int
    user_id: int
    status: OrderStatus
    lines: list[Line]
    subtotal_cents: int
    discount_code: str | None
    discount_cents: int
    total_cents: int
    created_at: datetime


def _hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ITERATIONS)


def _check_quantity(quantity: int) -> None:
    if not 1 <= quantity <= MAX_QUANTITY_PER_LINE:
        raise InvalidError(f"quantity must be between 1 and {MAX_QUANTITY_PER_LINE}")


class Shop:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.users: dict[int, User] = {}
        self.products: dict[int, Product] = {}
        self.carts: dict[int, Cart] = {}
        self.orders: dict[int, Order] = {}
        self._tokens: dict[str, int] = {}
        self._next_user_id = 1
        self._next_product_id = 1
        self._next_order_id = 1

    # -- auth -------------------------------------------------------------

    def register(self, email: str, password: str, role: Role = "customer") -> User:
        normalised = email.strip().lower()
        if len(password) < 8:
            raise InvalidError("password must be at least 8 characters")
        with self._lock:
            if any(u.email == normalised for u in self.users.values()):
                raise ConflictError("email already registered")
            salt = secrets.token_bytes(16)
            user = User(
                id=self._next_user_id,
                email=normalised,
                salt=salt,
                password_hash=_hash_password(password, salt),
                role=role,
            )
            self.users[user.id] = user
            self._next_user_id += 1
            return user

    def login(self, email: str, password: str) -> str:
        normalised = email.strip().lower()
        with self._lock:
            user = next((u for u in self.users.values() if u.email == normalised), None)
            if user is None or not hmac.compare_digest(
                user.password_hash, _hash_password(password, user.salt)
            ):
                raise AuthError("invalid credentials")
            token = secrets.token_urlsafe(24)
            self._tokens[token] = user.id
            return token

    def logout(self, token: str) -> None:
        with self._lock:
            self._tokens.pop(token, None)

    def user_for_token(self, token: str) -> User:
        with self._lock:
            user_id = self._tokens.get(token)
            if user_id is None:
                raise AuthError("invalid or expired token")
            return self.users[user_id]

    # -- catalogue --------------------------------------------------------

    def list_products(
        self,
        *,
        page: int = 1,
        page_size: int = 10,
        category: str | None = None,
        query: str | None = None,
    ) -> tuple[list[Product], int]:
        with self._lock:
            items = sorted(self.products.values(), key=lambda p: p.id)
        if category:
            items = [p for p in items if p.category.casefold() == category.casefold()]
        if query:
            needle = query.casefold()
            items = [p for p in items if needle in p.name.casefold()]
        start = (page - 1) * page_size
        return items[start : start + page_size], len(items)

    def get_product(self, product_id: int) -> Product:
        with self._lock:
            product = self.products.get(product_id)
        if product is None:
            raise NotFoundError("product not found")
        return product

    def categories(self) -> list[str]:
        with self._lock:
            return sorted({p.category for p in self.products.values()})

    def create_product(
        self,
        actor: User,
        *,
        name: str,
        category: str,
        price_cents: int,
        stock: int,
        description: str = "",
    ) -> Product:
        self._require_admin(actor)
        with self._lock:
            product = Product(
                id=self._next_product_id,
                name=name,
                description=description,
                category=category,
                price_cents=price_cents,
                stock=stock,
            )
            self.products[product.id] = product
            self._next_product_id += 1
            return product

    def update_product(
        self,
        actor: User,
        product_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        category: str | None = None,
        price_cents: int | None = None,
        stock: int | None = None,
    ) -> Product:
        self._require_admin(actor)
        with self._lock:
            product = self.get_product(product_id)
            if name is not None:
                product.name = name
            if description is not None:
                product.description = description
            if category is not None:
                product.category = category
            if price_cents is not None:
                product.price_cents = price_cents
            if stock is not None:
                product.stock = stock
            return product

    @staticmethod
    def _require_admin(actor: User) -> None:
        if actor.role != "admin":
            raise ForbiddenError("admin role required")

    # -- cart -------------------------------------------------------------

    def cart(self, user: User) -> CartView:
        with self._lock:
            cart = self.carts.setdefault(user.id, Cart())
            lines = []
            for product_id, quantity in cart.quantities.items():
                product = self.products[product_id]
                lines.append(Line(product.id, product.name, product.price_cents, quantity))
            subtotal = sum(line.line_total_cents for line in lines)
            discount = 0
            if cart.discount_code is not None:
                discount = percent_of(subtotal, DISCOUNT_CODES[cart.discount_code])
            return CartView(
                lines=lines,
                subtotal_cents=subtotal,
                discount_code=cart.discount_code,
                discount_cents=discount,
                total_cents=subtotal - discount,
            )

    def add_to_cart(self, user: User, product_id: int, quantity: int) -> CartView:
        _check_quantity(quantity)
        with self._lock:
            product = self.get_product(product_id)
            cart = self.carts.setdefault(user.id, Cart())
            new_quantity = cart.quantities.get(product_id, 0) + quantity
            self._check_line(product, new_quantity)
            cart.quantities[product_id] = new_quantity
            return self.cart(user)

    def set_quantity(self, user: User, product_id: int, quantity: int) -> CartView:
        _check_quantity(quantity)
        with self._lock:
            cart = self.carts.setdefault(user.id, Cart())
            if product_id not in cart.quantities:
                raise NotFoundError("product is not in the cart")
            self._check_line(self.get_product(product_id), quantity)
            cart.quantities[product_id] = quantity
            return self.cart(user)

    def remove_from_cart(self, user: User, product_id: int) -> CartView:
        with self._lock:
            cart = self.carts.setdefault(user.id, Cart())
            if cart.quantities.pop(product_id, None) is None:
                raise NotFoundError("product is not in the cart")
            return self.cart(user)

    def apply_discount(self, user: User, code: str) -> CartView:
        normalised = code.strip().upper()
        if normalised not in DISCOUNT_CODES:
            raise InvalidError("unknown discount code")
        with self._lock:
            self.carts.setdefault(user.id, Cart()).discount_code = normalised
            return self.cart(user)

    def remove_discount(self, user: User) -> CartView:
        with self._lock:
            self.carts.setdefault(user.id, Cart()).discount_code = None
            return self.cart(user)

    @staticmethod
    def _check_line(product: Product, quantity: int) -> None:
        if quantity > MAX_QUANTITY_PER_LINE:
            raise ConflictError(f"at most {MAX_QUANTITY_PER_LINE} of each product per cart")
        if quantity > product.stock:
            raise ConflictError(f"insufficient stock for {product.name}")

    # -- orders -----------------------------------------------------------

    def checkout(self, user: User) -> Order:
        with self._lock:
            view = self.cart(user)
            if not view.lines:
                raise ConflictError("cart is empty")
            for line in view.lines:
                if line.quantity > self.products[line.product_id].stock:
                    raise ConflictError(f"insufficient stock for {line.name}")
            for line in view.lines:
                self.products[line.product_id].stock -= line.quantity
            order = Order(
                id=self._next_order_id,
                user_id=user.id,
                status="pending",
                lines=view.lines,
                subtotal_cents=view.subtotal_cents,
                discount_code=view.discount_code,
                discount_cents=view.discount_cents,
                total_cents=view.total_cents,
                created_at=datetime.now(UTC),
            )
            self.orders[order.id] = order
            self._next_order_id += 1
            self.carts[user.id] = Cart()
            return order

    def list_orders(self, user: User) -> list[Order]:
        with self._lock:
            mine = [o for o in self.orders.values() if o.user_id == user.id]
        return sorted(mine, key=lambda o: o.id, reverse=True)

    def get_order(self, user: User, order_id: int) -> Order:
        with self._lock:
            order = self.orders.get(order_id)
        # Someone else's order is reported as missing so ids do not leak.
        if order is None or order.user_id != user.id:
            raise NotFoundError("order not found")
        return order

    def cancel_order(self, user: User, order_id: int) -> Order:
        with self._lock:
            order = self.orders.get(order_id)
            if order is None:
                raise NotFoundError("order not found")
            if order.status != "pending":
                raise ConflictError("only pending orders can be cancelled")
            for line in order.lines:
                self.products[line.product_id].stock += line.quantity
            order.status = "cancelled"
            return order

    # -- seed data --------------------------------------------------------

    @classmethod
    def seeded(cls) -> Shop:
        shop = cls()
        admin = shop.register("admin@shoplite.test", "admin-pass-123", role="admin")
        shop.register("alice@shoplite.test", "alice-pass-123")
        shop.register("bob@shoplite.test", "bob-pass-123")
        catalogue: list[tuple[str, str, int, int, str]] = [
            ("The Pragmatic Tester", "books", 3450, 12, "Field notes on testing real systems."),
            ("Patterns of Failure", "books", 2999, 5, "Why software breaks, case by case."),
            ("Async in Practice", "books", 1999, 20, "Event loops without the fear."),
            ("Pocket Regex Guide", "books", 899, 40, "Small book, sharp patterns."),
            ("Cast Iron Pan", "kitchen", 4500, 8, "26 cm, pre-seasoned."),
            ("Pour-Over Kettle", "kitchen", 3995, 6, "Gooseneck spout, 1 litre."),
            ("Bamboo Cutting Board", "kitchen", 1250, 25, "Large, with juice groove."),
            ("Espresso Cups (set of 4)", "kitchen", 1875, 3, "Double-walled glass."),
            ("Cooperative Puzzle Box", "games", 2495, 10, "Two players, one escape."),
            ("Tile Laying Game", "games", 3299, 7, "Build a city one tile at a time."),
            ("Deck of Logic Cards", "games", 650, 50, "Fifty brain teasers."),
            ("Retro Pixel Dice", "games", 1, 100, "One cent. Yes, really."),
        ]
        for name, category, price, stock, description in catalogue:
            shop.create_product(
                admin,
                name=name,
                category=category,
                price_cents=price,
                stock=stock,
                description=description,
            )
        return shop
