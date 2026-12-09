"""Tests that adapt between runs: carry over what did not change.

A story whose fingerprint (its text and criteria, the test data and the API
document) is the same as in the project's previous run keeps that run's test
cases and test files; only new or changed stories are planned and written
again. A carried-over test the application no longer passes goes through the
usual triage and repair loop, and the repaired file is what the next run
inherits. Runs get cheaper and test identities stay stable across runs.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from proofline.agents.planner import TestCase, TestPlan
from proofline.history import stories_of

if TYPE_CHECKING:
    from proofline.specs import Story, StorySet
    from proofline.storage.models import Run
    from proofline.storage.repo import Repository

_CASE = re.compile(r"^TC-(\d{3})$")


def openapi_text_of(run: Run) -> str:
    inputs = run.config.get("inputs")
    if isinstance(inputs, dict) and inputs.get("openapi"):
        return str(inputs["openapi"])
    path = run.config.get("openapi")
    try:
        return Path(path).read_text(encoding="utf-8") if path else ""
    except OSError:
        return ""


def fingerprint(story: Story, stories: StorySet, openapi_text: str) -> str:
    data = json.dumps(
        [story.model_dump(), stories.test_data, hashlib.sha256(openapi_text.encode()).hexdigest()],
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass
class Carry:
    source: str
    unchanged: list[str]  # story ids carried over
    cases: list[TestCase]  # their test cases, ids kept
    work_keys: list[str]  # story work keys ("US-01", "US-01:ui") carried over

    @property
    def next_number(self) -> int:
        numbers = [int(m.group(1)) for c in self.cases if (m := _CASE.match(c.id))]
        return max(numbers, default=0) + 1


async def carry_over(repo: Repository, run: Run, previous: Run | None) -> Carry | None:
    """What this run can take from the previous run, or None (plan everything)."""
    if previous is None or not previous.plan or not run.config.get("adapt", True):
        return None
    now, before = stories_of(run), stories_of(previous)
    if now is None or before is None:
        return None
    now_api, before_api = openapi_text_of(run), openapi_text_of(previous)
    old = {s.id: fingerprint(s, before, before_api) for s in before.stories}
    done = {k for k, w in (await repo.story_status(previous.id)).items() if w.status == "done"}
    plan = TestPlan.model_validate(previous.plan)
    planned = {c.story_id for c in plan.cases}
    authored = {key.split(":")[0] for key in done}
    # Carried over: unchanged, and either written then, or with nothing to test then.
    # A story whose tests failed to be written is planned and written again.
    unchanged = [
        s.id
        for s in now.stories
        if old.get(s.id) == fingerprint(s, now, now_api)
        and (s.id in authored or s.id not in planned)
    ]
    if not unchanged:
        return None
    keep = set(unchanged)
    return Carry(
        source=previous.id,
        unchanged=unchanged,
        cases=[c for c in plan.cases if c.story_id in keep],
        work_keys=sorted(k for k in done if k.split(":")[0] in keep),
    )


def renumber(cases: list[TestCase], start: int) -> list[TestCase]:
    """New cases continue after the carried-over ones, so ids never collide."""
    return [c.model_copy(update={"id": f"TC-{start + i:03d}"}) for i, c in enumerate(cases)]
