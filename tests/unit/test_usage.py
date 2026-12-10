"""Monthly usage limits per organization (QA 10): runs, model budget, projects."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select, update

from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline import tenancy, usage
from proofline.storage.models import Organization, Run
from proofline.wiring import App


def test_the_month_resets_on_the_first() -> None:
    now = datetime(2026, 12, 20, 15, tzinfo=UTC)
    assert usage.month_start(now) == datetime(2026, 12, 1, tzinfo=UTC)
    assert usage.next_month(now) == datetime(2027, 1, 1, tzinfo=UTC)
    assert usage.next_month(datetime(2026, 3, 9, tzinfo=UTC)) == datetime(2026, 4, 1, tzinfo=UTC)


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        yield app


async def _org(state: App) -> Organization:
    with tenancy.system():
        async with state.repo.session() as s:
            org = await s.scalar(select(Organization).where(Organization.name == "Acme"))
    assert org is not None
    return org


async def _spend(state: App, usd: float) -> None:
    with tenancy.system():
        async with state.repo.session() as s:
            await s.execute(update(Run).values(cost_usd=usd))


async def test_runs_stop_at_the_quota_and_the_budget(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        first = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        assert first.status_code == 303
        with tenancy.system():
            run = await state.repo.get_run(first.headers["location"].removeprefix("/review/"))
        assert run.config["max_usd"] <= usage.PLANS["free"].model_usd  # never above the month

        await _spend(state, 4.995)  # the free plan's $5 is used up
        refused = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        assert refused.status_code == 409
        assert "used its $5.00 model budget" in refused.text

        await _spend(state, 0.0)
        with tenancy.system():
            org = await _org(state)
            await state.accounts.set_plan(org.id, plan="free")
        for _ in range(usage.PLANS["free"].runs - 1):  # fill the run quota
            await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        full = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        assert full.status_code == 409
        assert "used its 20 runs for this month" in full.text

        page = await client.get("/settings/usage")
        assert "20<small> of 20</small>" in page.text
        assert "Free" in page.text


async def test_an_owner_caps_the_budget_below_the_plan(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        org = await _org(state)
        with tenancy.system():
            await state.accounts.set_plan(org.id, plan="team")
        saved = await client.post("/settings/usage/cap", data={"cap": "12.5"}, headers=SAME)
        assert "capped at $12.50" in saved.text
        started = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        with tenancy.system():
            run = await state.repo.get_run(started.headers["location"].removeprefix("/review/"))
            used = await usage.usage(state.repo, await _org(state))
        assert used.cap_usd == 12.5
        assert run.config["max_usd"] <= 12.5
        bad = await client.post("/settings/usage/cap", data={"cap": "lots"}, headers=SAME)
        assert bad.status_code == 400
        cleared = await client.post("/settings/usage/cap", data={"cap": ""}, headers=SAME)
        assert "Cap removed" in cleared.text


async def test_the_free_plan_has_one_project_besides_the_sample(
    state: App, idp: FakeIdP, repo_root: Path
) -> None:
    stories = (repo_root / "benchmark/shoplite/stories.yaml").read_text()
    openapi = (repo_root / "benchmark/shoplite/openapi.json").read_text()
    form = {"base_url": "https://shop.acme.com", "stories_text": stories, "openapi_text": openapi}
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)  # does not count
        one = await client.post("/settings/projects/new", data={"name": "Shop", **form},
                                headers=SAME)  # fmt: skip
        assert one.status_code == 303
        two = await client.post("/settings/projects/new", data={"name": "Admin", **form},
                                headers=SAME)  # fmt: skip
        assert two.status_code == 400
        assert "The Free plan includes 1 project" in two.text


async def test_the_operators_organization_has_no_limits(state: App) -> None:
    with tenancy.system():
        async with state.repo.session() as s:
            default = await s.get(Organization, tenancy.DEFAULT_ORG)
    assert default is not None
    assert await usage.check(state.repo, default) is None


async def test_a_ceiling_bounds_what_all_customers_cost_together(state: App, idp: FakeIdP) -> None:
    state.settings.platform_monthly_usd = 3.0
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        first = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        assert first.status_code == 303
        await _spend(state, 2.5)

        await new_org(client, idp, "other@globex.test", "Globex")  # its own $5 is untouched
        await client.post("/settings/projects/sample", headers=SAME)
        second = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        with tenancy.system():
            run = await state.repo.get_run(second.headers["location"].removeprefix("/review/"))
        assert run.config["max_usd"] == 0.5  # what is left for everyone
        async with state.repo.session() as s:
            with tenancy.system():
                await s.execute(update(Run).where(Run.id == run.id).values(cost_usd=0.5))
        refused = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        assert "deployment has reached its model budget" in refused.text

        # Deleting the organization does not give the money back.
        await client.post("/settings/data/delete-organization", data={"confirm": "Globex"},
                          headers=SAME)  # fmt: skip
        left = await usage.platform_left(state.repo, 3.0, datetime.now(UTC))
        assert left == pytest.approx(0.0)


async def test_one_person_cannot_collect_free_budgets(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        for name in ("Two Ltd", "Three Ltd"):
            made = await client.post("/onboarding", data={"name": name}, headers=SAME)
            assert made.status_code == 303
        fourth = await client.post("/onboarding", data={"name": "Four Ltd"}, headers=SAME)
        assert fourth.status_code == 400
        assert "already own 3 organizations on the Free plan" in fourth.text
