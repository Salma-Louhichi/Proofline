"""Tests that adapt between runs: unchanged stories keep their cases and tests,
only what changed is planned and written again."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from fakes import (
    API_ONLY,
    PLAN,
    FakeSandbox,
    ScriptedLLM,
    author,
    drive_new_run,
    make_engine_for,
    new_run,
)
from proofline.guardrails.targets import TargetRegistry
from proofline.storage.repo import Repository


async def _second(
    repo: Repository,
    registry: TargetRegistry,
    tmp_path: Path,
    steps: list[object],
    **options: Any,
) -> tuple[str, ScriptedLLM]:
    run_id = await new_run(repo, registry, **options)
    llm = ScriptedLLM(steps)
    await make_engine_for(repo, registry, tmp_path / run_id, llm, FakeSandbox()).drive(run_id)
    return run_id, llm


async def test_unchanged_stories_are_not_planned_or_written_again(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    first = await drive_new_run(repo, registry, tmp_path)
    second, llm = await _second(repo, registry, tmp_path, [])
    assert llm.calls == 0  # no planner, no author: nothing changed
    run1, run2 = await repo.get_run(first), await repo.get_run(second)
    assert run2.plan == run1.plan
    assert await repo.test_files(second) == await repo.test_files(first)
    assert run2.state == "completed"
    [adapted] = [e for e in await repo.events(second) if e.kind == "suite_adapted"]
    assert adapted.detail["source"] == first
    assert adapted.detail["planned"] == []


async def test_a_changed_story_alone_is_planned_and_written(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, repo_root: Path
) -> None:
    first = await drive_new_run(repo, registry, tmp_path)
    stories = yaml.safe_load((repo_root / "benchmark/shoplite/stories.yaml").read_text())
    story = next(s for s in stories["stories"] if s["id"] == "US-08")
    story["acceptance_criteria"][0]["text"] += " (changed)"
    changed = tmp_path / "stories.yaml"
    changed.write_text(yaml.safe_dump(stories))

    run_id = await new_run(repo, registry)
    run = await repo.get_run(run_id)
    await repo.update_run(run_id, config={**run.config, "stories": str(changed)})
    us08 = {"cases": [PLAN["cases"][0]]}  # the planner only sees US-08
    llm = ScriptedLLM([us08, *[author] * 20])
    await make_engine_for(repo, registry, tmp_path / "b", llm, FakeSandbox()).drive(run_id)

    plan = (await repo.get_run(run_id)).plan
    assert plan is not None
    ids = {c["story_id"]: c["id"] for c in plan["cases"]}
    assert ids == {"US-04": "TC-002", "US-08": "TC-003"}  # carried, then continued
    before, after = await repo.test_files(first), await repo.test_files(run_id)
    us04 = [p for p in after if p.startswith("us04")]
    assert us04
    assert all(after[p] == before[p] for p in us04)
    assert any(p.startswith("us08") for p in after)
    [adapted] = [e for e in await repo.events(run_id) if e.kind == "suite_adapted"]
    assert adapted.detail["planned"] == ["US-08"]


async def test_fresh_writes_everything_again(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    await drive_new_run(repo, registry, tmp_path)
    run_id, llm = await _second(repo, registry, tmp_path, [API_ONLY, *[author] * 20], fresh=True)
    assert llm.calls > 0
    assert not [e for e in await repo.events(run_id) if e.kind == "suite_adapted"]
