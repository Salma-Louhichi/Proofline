"""Organizations cannot see or touch each other's data (ORM layer, SQLite).

The same guarantees on PostgreSQL, enforced by row-level security even for raw
SQL, are in tests/integration/test_postgres_rls.py.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from proofline import tenancy
from proofline.storage.accounts import AccountError, Accounts
from proofline.storage.migrate import upgrade_async
from proofline.storage.models import BugReport
from proofline.storage.repo import Repository, RunNotFoundError, make_engine


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    await upgrade_async(url)  # the migrations, so the default organization exists
    repo = Repository(make_engine(url))
    yield repo
    await repo.engine.dispose()


async def two_orgs(repo: Repository) -> tuple[str, str, str, str]:
    accounts = Accounts(repo)
    alice = await accounts.upsert_user(issuer="i", subject="a", email="a@acme.test", name="A")
    bob = await accounts.upsert_user(issuer="i", subject="b", email="b@globex.test", name="B")
    acme = await accounts.create_org("Acme", alice.id)
    globex = await accounts.create_org("Globex", bob.id)
    with tenancy.acting_for(acme.id):
        run_a = (await repo.create_run("shoplite", {"model": "m"})).id
        await repo.add_bug_report(run_a, title="acme bug", severity="major", body="b")
    with tenancy.acting_for(globex.id):
        run_g = (await repo.create_run("shoplite", {"model": "m"})).id
        await repo.add_bug_report(run_g, title="globex bug", severity="major", body="b")
    return acme.id, globex.id, run_a, run_g


async def test_each_organization_sees_only_its_runs(repo: Repository) -> None:
    acme, globex, run_a, run_g = await two_orgs(repo)
    with tenancy.acting_for(acme):
        assert [r.id for r in await repo.list_runs()] == [run_a]
        with pytest.raises(RunNotFoundError):
            await repo.get_run(run_g)
        assert await repo.bug_reports(run_g) == []
        bug_id = await _bug_id(repo, run_g, globex)
        with pytest.raises(KeyError):
            await repo.get_bug_report(bug_id)
    with tenancy.system():
        assert {r.id for r in await repo.list_runs()} == {run_a, run_g}


async def _insert(repo: Repository, row: BugReport) -> None:
    async with repo.session() as s:
        s.add(row)


async def _bug_id(repo: Repository, run_id: str, org: str) -> int:
    with tenancy.acting_for(org):
        return (await repo.bug_reports(run_id))[0].id


async def test_writes_cannot_reach_another_organization(repo: Repository) -> None:
    acme, globex, _run_a, run_g = await two_orgs(repo)
    bug_g = await _bug_id(repo, run_g, globex)
    with tenancy.acting_for(acme):
        await repo.update_run(run_g, stop_reason="tampered")
        await repo.update_bug_report(bug_g, status="approved")
        with pytest.raises(RunNotFoundError):
            await repo.request_cancel(run_g)
    with tenancy.acting_for(globex):
        run = await repo.get_run(run_g)
        assert run.stop_reason is None
        assert not run.cancel_requested
        assert (await repo.get_bug_report(bug_g)).status == "draft"


async def test_rows_are_stamped_and_cross_org_inserts_refused(repo: Repository) -> None:
    acme, globex, run_a, _ = await two_orgs(repo)
    with tenancy.acting_for(acme):
        report = await repo.add_bug_report(run_a, title="t", severity="minor", body="b")
        assert report.org_id == acme
        forged = BugReport(org_id=globex, run_id=run_a, title="x", severity="minor", body="b")
        with pytest.raises(tenancy.TenancyError):
            await _insert(repo, forged)
    # System scope (the worker) takes the organization from the run.
    event_org = None
    await repo.record(run_a, "note")
    with tenancy.acting_for(acme):
        event_org = (await repo.events(run_a))[-1].org_id
    assert event_org == acme


async def test_denied_scope_sees_nothing(repo: Repository) -> None:
    await two_orgs(repo)
    with tenancy.acting_for(tenancy.DENIED):
        assert await repo.list_runs() == []
        assert await repo.waiting_runs() == []


async def test_projects_and_api_keys_are_per_organization(repo: Repository) -> None:
    acme, globex, _, _ = await two_orgs(repo)
    accounts = Accounts(repo)
    fields = {"slug": "shop", "name": "Shop", "base_url": "https://shop.acme.test",
              "test_env": True, "stories": "stories: []", "openapi": "{}"}  # fmt: skip
    with tenancy.acting_for(acme):
        await accounts.create_project(acme, None, **fields)
        with pytest.raises(AccountError):
            await accounts.create_project(acme, None, **fields)
        _key, secret = await accounts.create_api_key(acme, "ci", "usr")
    with tenancy.acting_for(globex):
        assert await accounts.get_project(acme, "shop") is None  # filtered even if asked
        await accounts.create_project(globex, None, **fields)  # same slug, other org: fine
        assert await accounts.api_keys(acme) == []
    with tenancy.acting_for(tenancy.DENIED):
        key = await accounts.resolve_api_key(secret)  # looked up before the org is known
    assert key is not None
    assert key.org_id == acme
    assert await accounts.resolve_api_key("pl_wrong") is None


async def test_last_owner_cannot_leave(repo: Repository) -> None:
    accounts = Accounts(repo)
    user = await accounts.upsert_user(issuer="i", subject="s", email="o@x.test", name="O")
    org = await accounts.create_org("Solo", user.id)
    with pytest.raises(AccountError):
        await accounts.set_role(org.id, user.id, "viewer")


async def test_invitations_become_memberships_on_sign_in(repo: Repository) -> None:
    accounts = Accounts(repo)
    owner = await accounts.upsert_user(issuer="i", subject="o", email="o@x.test", name="O")
    org = await accounts.create_org("Team", owner.id)
    with tenancy.acting_for(org.id):
        await accounts.invite(org.id, "New@X.test", "reviewer", owner.id)
    newcomer = await accounts.upsert_user(issuer="i", subject="n", email="new@x.test", name="N")
    assert await accounts.accept_invitations(newcomer) == [org.id]
    assert await accounts.role(org.id, newcomer.id) == "reviewer"
    with tenancy.acting_for(org.id):
        assert await accounts.invitations(org.id) == []
