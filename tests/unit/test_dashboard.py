"""The project dashboard: numbers from recorded runs, an honest estimate, and
charts that never rely on colour alone."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import drive_new_run
from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline.guardrails.targets import TargetRegistry
from proofline.storage.repo import Repository
from proofline.web import dashboard
from proofline.wiring import App

EVERYTHING = SimpleNamespace(id=None)  # list_runs(project_id=None): the registered target's runs


async def test_the_numbers_come_from_the_runs(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    first = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    await drive_new_run(repo, registry, tmp_path)  # fixed, and carried over
    board = await dashboard.build(repo, EVERYTHING)  # type: ignore[arg-type]
    assert board.points[0].run_id == first  # oldest first
    one, two = board.points
    assert one.criteria["failing"] == 1
    assert two.criteria["failing"] == 0
    assert board.passing_change == 1
    assert one.written > 0
    assert two.written == 0  # carried over: not written again, not counted as saved work
    assert one.minutes_saved > two.minutes_saved > 0
    assert board.caught == 0
    assert board.precision is None  # nothing decided yet

    [bug] = await repo.bug_reports(first)
    await repo.update_bug_report(bug.id, status="approved")
    board = await dashboard.build(repo, EVERYTHING)  # type: ignore[arg-type]
    assert board.caught == 1
    assert board.precision == 100
    assert board.cost == pytest.approx(sum(p.cost for p in board.points))


async def test_the_charts_have_a_mark_and_a_tooltip_per_value(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    await drive_new_run(repo, registry, tmp_path)
    board = await dashboard.build(repo, EVERYTHING)  # type: ignore[arg-type]
    assert len(board.dots) == 2
    assert len(board.costs) == 2
    assert {m.kind for m in board.stacked} >= {"passing", "failing", "untested"}
    assert all(m.label and m.h >= 1 for m in board.stacked)
    assert len(board.line.split()) == 2
    assert all(0 <= m.x <= dashboard.W for m in board.stacked)


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        yield app


async def test_the_page_shows_tiles_charts_and_a_table(
    state: App, idp: FakeIdP, repo: Repository, registry: TargetRegistry, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        empty = await client.get("/settings/projects/shoplite-sample/dashboard")
        assert "No results yet" in empty.text
        project_page = await client.get("/settings/projects/shoplite-sample")
        assert "/settings/projects/shoplite-sample/dashboard" in project_page.text

        await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
        real = await dashboard.build(repo, EVERYTHING)  # type: ignore[arg-type]

        async def with_runs(*args: object, **kwargs: object) -> dashboard.Dashboard:
            return real

        monkeypatch.setattr(dashboard, "build", with_runs)
        page = await client.get("/settings/projects/shoplite-sample/dashboard")
    assert "Acceptance criteria passing" in page.text
    assert 'fill="url(#hatch)"' in page.text  # failing is hatched, not colour alone
    assert "<title>" in page.text  # a tooltip on every mark
    assert "The same, as a table" in page.text
    assert "15 minutes to write a test" in page.text
