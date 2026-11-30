"""ShopLite application factory.

Run locally with ``uvicorn shoplite.app:create_app --factory``.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from shoplite import __version__, api, ui
from shoplite.domain import AuthError, Shop, ShopError

DESCRIPTION = """\
ShopLite is a small online shop: accounts, a product catalogue, a cart with
discount codes, checkout and order history. Prices and totals are integer cents.

Authenticate with `POST /api/auth/login` and send the token as
`Authorization: Bearer <token>`.
"""


def _test_mode_from_env() -> bool:
    return os.environ.get("SHOPLITE_TEST_MODE", "").lower() in {"1", "true", "yes"}


async def _shop_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ShopError)
    headers = {"WWW-Authenticate": "Bearer"} if isinstance(exc, AuthError) else None
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=headers)


def create_app(*, test_mode: bool | None = None) -> FastAPI:
    test_mode = _test_mode_from_env() if test_mode is None else test_mode
    app = FastAPI(title="ShopLite", version=__version__, description=DESCRIPTION)
    app.state.shop = Shop.seeded()
    app.add_exception_handler(ShopError, _shop_error_handler)
    app.include_router(api.router)
    if test_mode:
        app.include_router(api.test_router)
    app.include_router(ui.router)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    return app
