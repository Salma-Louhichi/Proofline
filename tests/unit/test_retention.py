"""Retention and erasure: old finished runs go, everything else stays; deleting an
organization removes all it holds and nothing of anyone else's."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from idp import SAME, FakeIdP, new_org, sign_in, sso_app, web_client
from proofline import audit, retention, tenancy
from proofline.storage.models import AuditEvent, Organization, Project, Run, RunEvent
from proofline.wiring import App


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        yield app


async def _org(state: App, name: str) -> Organization:
    with tenancy.system():
        async with state.repo.session() as s:
            org = await s.scalar(select(Organization).where(Organization.name == name))
    assert org is not None
    return org


async def _count(state: App, model: type, **where: object) -> int:
    with tenancy.system():
        async with state.repo.session() as s:
            query = select(func.count()).select_from(model)
            for key, value in where.items():
                query = query.where(getattr(model, key) == value)
            return int(await s.scalar(query) or 0)


async def _runs(client: object, n: int) -> list[str]:
    ids = []
    for _ in range(n):
        started = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)  # type: ignore[attr-defined]
        ids.append(started.headers["location"].removeprefix("/review/"))
    return ids


async def test_old_finished_runs_are_purged_and_the_rest_kept(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        old_done, old_waiting, recent = await _runs(client, 3)
        page = await client.post("/settings/data/retention", data={"days": "30"}, headers=SAME)
        assert "older than 30 days are deleted" in page.text
    org = await _org(state, "Acme")
    long_ago = datetime.now(UTC) - timedelta(days=45)
    with tenancy.system():
        async with state.repo.session() as s:
            await s.execute(update(Run).where(Run.id.in_([old_done, old_waiting]))
                            .values(created_at=long_ago))  # fmt: skip
            await s.execute(update(Run).where(Run.id == old_done).values(state="completed"))
            await s.execute(update(Run).where(Run.id == old_waiting)
                            .values(state="awaiting_approval"))  # fmt: skip
    (state.settings.runs_dir / old_done).mkdir(parents=True)

    assert await retention.purge(state) == 1
    remaining = {r.id for r in await _all_runs(state)}
    assert remaining == {old_waiting, recent}  # waiting for a person, or recent: kept
    assert await _count(state, RunEvent, run_id=old_done) == 0  # children gone too
    assert not (state.settings.runs_dir / old_done).exists()  # and the files
    with tenancy.system():
        log = await audit.entries(state.repo, org.id, action="data.purged")
    assert log[0].target == "1 runs"
    assert await retention.purge(state) == 0  # nothing more


async def _all_runs(state: App) -> list[Run]:
    with tenancy.system():
        async with state.repo.session() as s:
            return list(await s.scalars(select(Run)))


async def test_without_retention_nothing_is_deleted(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        [run_id] = await _runs(client, 1)
        bad = await client.post("/settings/data/retention", data={"days": "7"}, headers=SAME)
        assert bad.status_code == 422
    with tenancy.system():
        async with state.repo.session() as s:
            await s.execute(update(Run).values(created_at=datetime(2020, 1, 1, tzinfo=UTC),
                                               state="completed"))  # fmt: skip
    assert await retention.purge(state) == 0
    assert [r.id for r in await _all_runs(state)] == [run_id]


async def test_the_owner_deletes_the_organization_and_only_it(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "boss@globex.test", "Globex")
        await client.post("/settings/projects/sample", headers=SAME)
        await _runs(client, 1)
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        await _runs(client, 2)
        await client.post("/settings/members/invite",
                          data={"email": "rev@acme.test", "role": "reviewer"}, headers=SAME)  # fmt: skip
        acme, globex = await _org(state, "Acme"), await _org(state, "Globex")

        wrong = await client.post("/settings/data/delete-organization",
                                  data={"confirm": "acme"}, headers=SAME)  # fmt: skip
        assert wrong.status_code == 400
        page = await client.get("/settings/data")
        assert "Delete Acme" in page.text
        assert "/legal/dpa" in page.text
        gone = await client.post("/settings/data/delete-organization",
                                 data={"confirm": "Acme"}, headers=SAME)  # fmt: skip
        assert gone.headers["location"] == "/onboarding"

    with tenancy.system():
        assert await state.accounts.get_org(acme.id) is None
    assert await _count(state, Run, org_id=acme.id) == 0
    assert await _count(state, Project, org_id=acme.id) == 0
    assert await _count(state, AuditEvent, org_id=acme.id) == 0
    assert await _count(state, Run, org_id=globex.id) == 1  # someone else's: untouched
    assert await _count(state, Project, org_id=globex.id) == 1


async def test_only_the_owner_may_delete(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/members/invite",
                          data={"email": "rev@acme.test", "role": "reviewer"}, headers=SAME)  # fmt: skip
        await sign_in(client, idp, "rev@acme.test")
        refused = await client.post("/settings/data/delete-organization",
                                    data={"confirm": "Acme"}, headers=SAME)  # fmt: skip
        assert refused.status_code == 403
    assert await _org(state, "Acme")


async def test_the_data_processing_agreement_is_public(state: App) -> None:
    state.settings.data_region = "the European Union: France Central (Paris)"
    async with web_client(state) as client:
        page = await client.get("/legal/dpa")
    assert page.status_code == 200
    assert "Article 28" in page.text
    assert "France Central (Paris)" in page.text
    assert "within 72 hours" in page.text
