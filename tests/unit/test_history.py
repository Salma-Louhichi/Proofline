"""Runs compared per acceptance criterion (QA 4) and the coverage view (QA 6)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from fakes import PLAN, FakeSandbox, ScriptedLLM, author, make_engine_for, new_run
from proofline import history
from proofline.guardrails.targets import TargetRegistry
from proofline.storage.repo import Repository, make_engine

API_ONLY = {"cases": [c for c in PLAN["cases"] if c["type"] == "api"]}


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


@pytest.fixture
def registry(repo_root: Path) -> TargetRegistry:
    return TargetRegistry.load(repo_root / "targets.yaml")


async def _run(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, failing: set[str]
) -> str:
    run_id = await new_run(repo, registry)
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM([API_ONLY, *[author] * 20]),
                             FakeSandbox(failing=failing))  # fmt: skip
    await engine.drive(run_id)
    return run_id


async def test_every_criterion_gets_a_status(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    run_id = await _run(repo, registry, tmp_path, {"test_tc001_x"})
    cov = await history.coverage(repo, await repo.get_run(run_id))
    assert cov is not None
    by_id = {c.id: c for c in cov.criteria}
    failing = [c for c in cov.criteria if c.status == "failing"]
    assert len(failing) == 1
    assert failing[0].bugs
    assert any(c.status == "passing" for c in cov.criteria)
    untested = [c for c in cov.criteria if c.status == "untested"]
    assert untested
    assert all(not c.tests for c in untested)
    assert cov.tested + cov.count("untested") == len(by_id)
    assert cov.ordered()[0].status == "failing"  # what needs attention comes first
    assert 0 < cov.percent_tested < 100


async def test_runs_are_compared_rule_by_rule(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    first = await _run(repo, registry, tmp_path, {"test_tc001_x"})
    second = await _run(repo, registry, tmp_path / "b", set())
    third = await _run(repo, registry, tmp_path / "c", {"test_tc001_x"})
    runs = {r: await repo.get_run(r) for r in (first, second, third)}
    previous = await history.previous_run(repo, runs[second])
    assert previous is not None
    assert previous.id == first
    covs = {r: await history.coverage(repo, run) for r, run in runs.items()}
    fixed = history.compare(covs[first], covs[second])  # type: ignore[arg-type]
    assert [c.status for c in fixed.fixed] == ["passing"]
    assert not fixed.newly_failing
    assert fixed.changed
    broken_again = history.compare(covs[second], covs[third])  # type: ignore[arg-type]
    assert len(broken_again.newly_failing) == 1
    same = history.compare(covs[third], covs[third])  # type: ignore[arg-type]
    assert len(same.still_failing) == 1
    assert not same.changed
    assert await history.previous_run(repo, runs[first]) is None


def test_a_failure_that_is_not_a_product_bug_says_nothing_either_way() -> None:
    outcome = history.TestOutcome
    assert history._status([]) == "untested"
    assert history._status([outcome("a", "skipped")]) == "untested"
    assert history._status([outcome("a", "passed")]) == "passing"
    assert history._status([outcome("a", "failed", "flaky"), outcome("b", "passed")]) == "unclear"
    assert history._status([outcome("a", "failed", "product_bug")]) == "failing"
