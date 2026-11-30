from __future__ import annotations

from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from proofline.storage.migrate import upgrade
from proofline.storage.models import Base


def test_migrations_build_exactly_the_models(tmp_path: Path) -> None:
    db = tmp_path / "m.sqlite"
    upgrade(f"sqlite+aiosqlite:///{db}")
    engine = create_engine(f"sqlite:///{db}")
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        tables = set(inspect(conn).get_table_names())
    assert diff == [], f"models and migrations differ; add a migration: {diff}"
    assert {"runs", "run_events", "story_work", "test_files"} <= tables


def test_upgrade_is_idempotent(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'm.sqlite'}"
    upgrade(url)
    upgrade(url)
