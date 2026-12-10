"""Runs over time, compared where it is stable: per acceptance criterion.

Test functions are written again on every run, so their names are not a stable
identity; the acceptance criteria are. Each run gives every criterion a status:

- ``passing``: it was tested and every test of it passed, at once or after triage
  repaired the test (the repaired test was run again, and it is the one published);
- ``failing``: a test of it failed and triage says the application is wrong
  (a product bug, confirmed or waiting for a human);
- ``unclear``: a test failed for another reason (a broken, flaky or
  environment-blocked test), so the run says nothing either way;
- ``untested``: no test ran for it (not planned, authoring failed, not run).

Two runs of the same project are compared on those statuses: newly failing,
fixed, still failing, coverage gained and lost (QA 4). The same statuses make
the coverage view (QA 6).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml
from sqlalchemy import select

from proofline.agents.planner import TestPlan
from proofline.report import case_id_of
from proofline.runner.models import Outcome, SandboxResult
from proofline.specs import StorySet
from proofline.storage.models import Run

if TYPE_CHECKING:
    from proofline.storage.repo import Repository

Status = Literal["passing", "failing", "unclear", "untested"]
_PRODUCT = {"product_bug"}


@dataclass
class TestOutcome:
    __test__ = False

    name: str
    outcome: str
    verdict: str | None = None
    repaired: bool = False


@dataclass
class CriterionResult:
    id: str
    text: str
    story_id: str
    status: Status = "untested"
    tests: list[TestOutcome] = field(default_factory=list)
    planned: int = 0
    authoring_error: str | None = None
    bugs: list[int] = field(default_factory=list)


@dataclass
class Coverage:
    run_id: str
    criteria: list[CriterionResult]

    def count(self, status: Status) -> int:
        return sum(1 for c in self.criteria if c.status == status)

    def ordered(self) -> list[CriterionResult]:
        """What needs attention first: failing, unclear, untested, then passing."""
        rank = {"failing": 0, "unclear": 1, "untested": 2, "passing": 3}
        return sorted(self.criteria, key=lambda c: (rank[c.status], c.id))

    @property
    def tested(self) -> int:
        return len(self.criteria) - self.count("untested")

    @property
    def percent_tested(self) -> int:
        return round(100 * self.tested / len(self.criteria)) if self.criteria else 0


@dataclass
class Comparison:
    previous_id: str
    newly_failing: list[CriterionResult]
    fixed: list[CriterionResult]
    still_failing: list[CriterionResult]
    gained: list[CriterionResult]  # untested before, tested now
    lost: list[CriterionResult]  # tested before, untested now

    @property
    def changed(self) -> bool:
        return bool(self.newly_failing or self.fixed or self.gained or self.lost)


def stories_of(run: Run) -> StorySet | None:
    """The stories the run was given: frozen in its settings, or its target's file."""
    inputs = run.config.get("inputs")
    try:
        if isinstance(inputs, dict) and inputs.get("stories"):
            return StorySet.model_validate(yaml.safe_load(inputs["stories"]))
        if run.config.get("stories"):
            return StorySet.load(Path(run.config["stories"]))
    except (OSError, ValueError):
        return None
    return None


async def coverage(repo: Repository, run: Run) -> Coverage | None:
    stories = stories_of(run)
    if stories is None or not run.plan:
        return None
    plan = TestPlan.model_validate(run.plan)
    by_case = await _outcomes_by_case(repo, run)
    authored = await repo.story_status(run.id)
    bugs: dict[str, list[int]] = {}
    for bug in await repo.bug_reports(run.id):
        if bug.criterion_id:
            bugs.setdefault(bug.criterion_id, []).append(bug.id)
    results = []
    for story in stories.stories:
        errors = [
            w.error for key, w in authored.items()
            if key.split(":")[0] == story.id and w.status == "failed" and w.error
        ]  # fmt: skip
        for criterion in story.acceptance_criteria:
            cases = [c for c in plan.cases if c.criterion_id == criterion.id]
            tests = [t for c in cases for t in by_case.get(c.id, [])]
            results.append(
                CriterionResult(
                    criterion.id, criterion.text, story.id, status=_status(tests), tests=tests,
                    planned=len(cases), authoring_error=errors[0] if errors and not tests else None,
                    bugs=bugs.get(criterion.id, []),
                )
            )  # fmt: skip
    return Coverage(run.id, results)


async def _outcomes_by_case(repo: Repository, run: Run) -> dict[str, list[TestOutcome]]:
    if not run.execution:
        return {}
    failures = {f.node_id: f for f in await repo.failures(run.id)}
    by_case: dict[str, list[TestOutcome]] = {}
    for case in SandboxResult.model_validate(run.execution).cases:
        case_id = case_id_of(case)
        if case_id:
            failure = failures.get(case.node_id)
            repaired = failure is not None and failure.status == "repaired"
            outcome = TestOutcome(
                case.name.split("[")[0],
                str(Outcome.PASSED if repaired else case.outcome),
                failure.verdict if failure else None,
                repaired,
            )
            by_case.setdefault(case_id, []).append(outcome)
    return by_case


def _status(tests: list[TestOutcome]) -> Status:
    ran = [t for t in tests if t.outcome != str(Outcome.SKIPPED)]
    if not ran:
        return "untested"
    bad = [t for t in ran if t.outcome in (str(Outcome.FAILED), str(Outcome.ERROR))]
    if not bad:
        return "passing"
    if any(t.verdict in _PRODUCT for t in bad):
        return "failing"
    return "unclear"


def compare(previous: Coverage, current: Coverage) -> Comparison:
    before = {c.id: c.status for c in previous.criteria}
    newly: list[CriterionResult] = []
    fixed: list[CriterionResult] = []
    still: list[CriterionResult] = []
    gained: list[CriterionResult] = []
    lost: list[CriterionResult] = []
    for criterion in current.criteria:
        was = before.get(criterion.id, "untested")
        now = criterion.status
        if now == "failing":
            (still if was == "failing" else newly).append(criterion)
        elif now == "passing" and was == "failing":
            fixed.append(criterion)
        if was == "untested" and now != "untested":
            gained.append(criterion)
        elif was != "untested" and now == "untested":
            lost.append(criterion)
    return Comparison(previous.run_id, newly, fixed, still, gained, lost)


async def previous_run(repo: Repository, run: Run) -> Run | None:
    """The latest earlier run of the same project (or registered target) that ran tests."""
    async with repo.session() as s:
        query = select(Run).where(Run.created_at < run.created_at, Run.id != run.id)
        query = (
            query.where(Run.project_id == run.project_id)
            if run.project_id
            else query.where(Run.project_id.is_(None), Run.target == run.target)
        )
        rows = await s.scalars(query.order_by(Run.created_at.desc()).limit(20))
        return next((r for r in rows if r.execution), None)
