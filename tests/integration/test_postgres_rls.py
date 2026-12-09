"""Row-level security on PostgreSQL: raw SQL, with no ORM filter, still cannot cross
organizations. Starts a throwaway PostgreSQL container (the compose image)."""

from __future__ import annotations

import shutil
import socket
import subprocess
import time
import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy import TextClause, text
from sqlalchemy.exc import DBAPIError

from proofline import tenancy
from proofline.storage.accounts import Accounts
from proofline.storage.migrate import upgrade_async
from proofline.storage.repo import Repository, make_engine

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker"),
]

IMAGE = (
    "pgvector/pgvector:pg17@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd"
)
PASSWORD = "rls-test-only"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    name, port = f"proofline-rls-{uuid.uuid4().hex[:6]}", _free_port()
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:5432",
         "-e", f"POSTGRES_PASSWORD={PASSWORD}", "-e", "POSTGRES_USER=proofline", IMAGE],
        check=True, capture_output=True,
    )  # fmt: skip
    try:
        for _ in range(60):
            ready = subprocess.run(
                ["docker", "exec", name, "pg_isready", "-U", "proofline", "-h", "127.0.0.1"],
                capture_output=True,
            )
            if ready.returncode == 0:
                break
            time.sleep(1)
        yield f"postgresql+asyncpg://proofline:{PASSWORD}@127.0.0.1:{port}/proofline"
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


@pytest.fixture
async def repo(postgres_url: str) -> AsyncIterator[Repository]:
    await upgrade_async(postgres_url)
    repo = Repository(make_engine(postgres_url))
    yield repo
    await repo.engine.dispose()


async def test_raw_sql_cannot_cross_organizations(repo: Repository) -> None:
    accounts = Accounts(repo)
    suffix = uuid.uuid4().hex[:6]
    alice = await accounts.upsert_user(issuer="i", subject=f"a{suffix}", email="a@x.test", name="A")
    bob = await accounts.upsert_user(issuer="i", subject=f"b{suffix}", email="b@y.test", name="B")
    acme = (await accounts.create_org(f"Acme {suffix}", alice.id)).id
    globex = (await accounts.create_org(f"Globex {suffix}", bob.id)).id
    with tenancy.acting_for(acme):
        run_a = (await repo.create_run("shoplite", {})).id
    with tenancy.acting_for(globex):
        run_g = (await repo.create_run("shoplite", {})).id

    with tenancy.acting_for(acme):
        async with repo.session() as s:
            visible = set(await s.scalars(text("SELECT id FROM runs")))
            assert run_a in visible
            assert run_g not in visible
            events = set(await s.scalars(text("SELECT DISTINCT org_id FROM run_events")))
            assert events == {acme}
            changed = await s.execute(
                text("UPDATE runs SET stop_reason = 'tampered' WHERE id = :id"), {"id": run_g}
            )
            assert changed.rowcount == 0  # type: ignore[attr-defined]
            deleted = await s.execute(text("DELETE FROM runs WHERE id = :id"), {"id": run_g})
            assert deleted.rowcount == 0  # type: ignore[attr-defined]

    forged = text(
        "INSERT INTO run_events (org_id, run_id, at, kind, detail) "
        "VALUES (:org, :run, now(), 'forged', '{}')"
    )
    with tenancy.acting_for(acme), pytest.raises(DBAPIError, match="row-level security"):
        await _sql(repo, forged, {"org": globex, "run": run_g})

    with tenancy.acting_for(tenancy.DENIED):
        async with repo.session() as s:
            assert await s.scalar(text("SELECT count(*) FROM runs")) == 0
            assert await s.scalar(text("SELECT current_user")) == "proofline_app"

    with tenancy.system():
        async with repo.session() as s:
            both = set(await s.scalars(text("SELECT id FROM runs")))
    assert {run_a, run_g} <= both
    with tenancy.acting_for(globex):
        assert (await repo.get_run(run_g)).stop_reason is None


async def _sql(
    repo: Repository, statement: TextClause, params: dict[str, str] | None = None
) -> None:
    async with repo.session() as s:
        await s.execute(statement, params or {})


async def test_the_application_role_cannot_switch_off_the_policies(repo: Repository) -> None:
    with tenancy.acting_for(tenancy.DENIED), pytest.raises(DBAPIError):
        await _sql(repo, text("ALTER TABLE runs DISABLE ROW LEVEL SECURITY"))


async def test_the_audit_log_is_separated_and_append_only(repo: Repository) -> None:
    from proofline import audit

    accounts = Accounts(repo)
    suffix = uuid.uuid4().hex[:6]
    owner = await accounts.upsert_user(issuer="i", subject=f"o{suffix}", email="o@x.test", name="O")
    acme = (await accounts.create_org(f"Acme {suffix}", owner.id)).id
    globex = (await accounts.create_org(f"Globex {suffix}", owner.id)).id
    await audit.record(repo, acme, "o@x.test", "bug.approved", "run r1 report #1")
    await audit.record(repo, globex, "o@x.test", "bug.rejected", "run r2 report #2")
    with tenancy.acting_for(acme):
        async with repo.session() as s:
            seen = set(await s.scalars(text("SELECT action FROM audit_events")))
        assert seen == {"bug.approved"}
        # The application role may add entries but never rewrite or erase them.
        with pytest.raises(DBAPIError, match="permission denied"):
            await _sql(repo, text("UPDATE audit_events SET action = 'nothing'"))
        with pytest.raises(DBAPIError, match="permission denied"):
            await _sql(repo, text("DELETE FROM audit_events"))
