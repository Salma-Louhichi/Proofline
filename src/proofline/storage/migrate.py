"""Run Alembic migrations from code (``proofline db upgrade``, worker and API start-up)."""

from __future__ import annotations

import asyncio

from alembic import command
from alembic.config import Config


def alembic_config(url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", "proofline.storage:migrations")
    config.set_main_option("sqlalchemy.url", url)
    return config


def upgrade(url: str, revision: str = "head") -> None:
    command.upgrade(alembic_config(url), revision)


async def upgrade_async(url: str) -> None:
    # Alembic's env.py runs its own event loop, so it must run in a thread.
    await asyncio.to_thread(upgrade, url)
