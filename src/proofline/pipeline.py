"""MVP pipeline: plan -> author (per story, in parallel) -> execute -> report.

Week 3 replaces this with a persisted state machine; the steps stay the same.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel, Field

from proofline.agents.author import AuthoredTests, author_tests
from proofline.agents.base import AgentError
from proofline.agents.planner import TestCase, TestPlan, plan_tests
from proofline.llm.budget import Budget, BudgetExceededError
from proofline.runner.models import CaseResult, Outcome, SandboxResult

if TYPE_CHECKING:
    from proofline.guardrails.targets import Target
    from proofline.llm.client import LLMClient
    from proofline.specs import StorySet

ExecuteFn = Callable[[Path, list[str]], Awaitable[SandboxResult]]
_CASE_IN_NAME = re.compile(r"test_tc(\d{3})", re.IGNORECASE)


class RunRecord(BaseModel):
    run_id: str
    target: str
    started_at: datetime
    finished_at: datetime | None = None
    status: str = "running"
    stop_reason: str | None = None
    model: str
    plan_cases: int = 0
    authored_files: list[str] = Field(default_factory=list)
    author_failures: dict[str, str] = Field(default_factory=dict)
    cost_usd: float = 0.0
    cost_by_agent: dict[str, float] = Field(default_factory=dict)
    llm_calls: int = 0


@dataclass
class RunOutcome:
    record: RunRecord
    plan: TestPlan | None = None
    authored: dict[str, AuthoredTests] = field(default_factory=dict)
    execution: SandboxResult | None = None


def case_id_of(test: CaseResult) -> str | None:
    match = _CASE_IN_NAME.search(test.name)
    return f"TC-{match.group(1)}" if match else None


async def run_pipeline(
    *,
    run_dir: Path,
    target: Target,
    stories: StorySet,
    openapi_text: str,
    client: LLMClient,
    budget: Budget,
    collect: ExecuteFn,
    execute: ExecuteFn,
    parallel_authors: int = 3,
) -> RunOutcome:
    run_dir.mkdir(parents=True, exist_ok=True)
    tests_dir = run_dir / "generated_tests"
    tests_dir.mkdir(exist_ok=True)
    record = RunRecord(
        run_id=run_dir.name, target=target.name, started_at=datetime.now(UTC), model=client.model
    )
    outcome = RunOutcome(record)
    try:
        planned = await plan_tests(client, budget, stories, openapi_text)
        outcome.plan = planned.output
        record.plan_cases = len(planned.output.cases)
        (run_dir / "plan.json").write_text(planned.output.model_dump_json(indent=2))

        semaphore = asyncio.Semaphore(parallel_authors)
        test_data = yaml.safe_dump(stories.test_data)

        async def author_story(story_id: str, cases: list[TestCase]) -> None:
            story = next(s for s in stories.stories if s.id == story_id)
            story_text = f"{story.id} {story.title}: {story.story}\n" + "\n".join(
                f"  {ac.id}: {ac.text}" for ac in story.acceptance_criteria
            )
            async with semaphore:
                try:
                    result = await author_tests(
                        client=client,
                        budget=budget,
                        cases=cases,
                        story_text=story_text,
                        openapi_text=openapi_text,
                        test_data=test_data,
                        root=tests_dir / story_id.lower().replace("-", ""),
                        # Each author collects only its own story's folder.
                        collect=lambda root: collect(root, ["--collect-only"]),
                    )
                except AgentError as exc:
                    record.author_failures[story_id] = str(exc)
                    return
            outcome.authored[story_id] = result.output

        async with asyncio.TaskGroup() as group:
            for story_id, cases in planned.output.by_story("api").items():
                group.create_task(author_story(story_id, cases))
        record.authored_files = sorted(
            str(p.relative_to(tests_dir)) for p in tests_dir.rglob("test_*.py")
        )

        outcome.execution = await execute(tests_dir, [])
        record.status = "completed"
    except* BudgetExceededError as group:
        record.status = "stopped"
        record.stop_reason = str(group.exceptions[0])
    finally:
        record.finished_at = datetime.now(UTC)
        record.cost_usd = round(budget.spent_usd, 6)
        record.cost_by_agent = {k: round(v, 6) for k, v in budget.spent_by_agent.items()}
        record.llm_calls = budget.calls
        (run_dir / "run.json").write_text(record.model_dump_json(indent=2))
        if outcome.execution is not None:
            (run_dir / "execution.json").write_text(
                json.dumps(outcome.execution.model_dump(mode="json"), indent=2)
            )
    return outcome


def failures(execution: SandboxResult) -> list[CaseResult]:
    return [c for c in execution.cases if c.outcome in (Outcome.FAILED, Outcome.ERROR)]
