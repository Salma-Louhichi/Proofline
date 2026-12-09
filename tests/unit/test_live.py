"""The run page as it happens: timeline, plain-words explanation, the small status
endpoint the page polls, and the sample project following the deployment."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import select

from fakes import PLAN, FakeSandbox, ScriptedLLM, author, make_engine_for, new_run
from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline import projects, tenancy
from proofline.guardrails.targets import TargetRegistry
from proofline.storage.models import Project
from proofline.storage.repo import Repository, make_engine
from proofline.web.live import duration, live_state
from proofline.wiring import App


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


async def test_a_finished_run_shows_every_stage_it_reached_and_how_long(
    repo: Repository, repo_root: Path, tmp_path: Path
) -> None:
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    run_id = await new_run(repo, registry)
    queued = await live_state(repo, await repo.get_run(run_id))
    assert queued.running
    assert queued.headline == "Waiting for a worker"
    assert [s.status for s in queued.steps][:2] == ["now", "todo"]

    engine = make_engine_for(
        repo, registry, tmp_path, ScriptedLLM([PLAN, *[author] * 20]), FakeSandbox()
    )
    run = await engine.drive(run_id)
    done = await live_state(repo, run)
    assert done.finished
    assert not done.running
    assert done.headline == "The run is finished"
    by_key = {s.key: s for s in done.steps}
    assert "review" not in by_key  # an optional gate shows only when it happened
    for key in ("plan", "explore", "write", "run", "triage", "report"):
        assert by_key[key].status == "done", key
        assert by_key[key].seconds is not None
    assert by_key["decide"].status == "todo"  # nothing needed a decision
    assert done.signature != queued.signature


def test_durations_read_like_a_clock() -> None:
    assert duration(None) == ""
    assert duration(7.9) == "7s"
    assert duration(125) == "2m 05s"
    assert duration(3 * 3600 + 120) == "3h 02m"


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        yield app


async def test_the_run_page_explains_the_stage_and_polls_quietly(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        started = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        page = await client.get(started.headers["location"])
        assert "Happening now" in page.text
        assert "Waiting for a worker" in page.text
        assert 'aria-label="Stages of this run"' in page.text
        assert "Notify me when it ends" in page.text
        assert 'hx-trigger="every 5s"' not in page.text  # no more full-page redraws
        assert "/static/live.js" in page.text

        run_id = started.headers["location"].removeprefix("/review/")
        status = await client.get(f"/review/{run_id}/live")
        assert status.status_code == 200
        body = status.json()
        assert body["state"] == "queued"
        assert body["running"] is True
        assert body["finished"] is False
        assert len(body["signature"]) == 16


async def test_a_sample_project_follows_the_deployments_address(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        # An older deployment gave the sample a wrong address (port 8000 on Azure).
        with tenancy.system():
            async with state.repo.session() as s:
                project = await s.scalar(select(Project).where(Project.slug == "shoplite-sample"))
            assert project is not None
            await state.accounts.update_project(
                project.org_id, project.id, base_url="http://shoplite:9999"
            )
        page = await client.get("/settings/projects/shoplite-sample")
        target = projects.sample_target(state.registry)
        assert target is not None
        assert target.url in page.text
        assert "http://shoplite:9999" not in page.text
        assert "sample app, verified" in page.text
