"""Test Planner: user stories + OpenAPI -> a risk-ranked test plan."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from proofline.agents.base import AgentResult, load_prompt, quote, run_agent

if TYPE_CHECKING:
    from proofline.llm.budget import Budget
    from proofline.llm.client import LLMClient
    from proofline.specs import StorySet

PROMPT_VERSION = "planner.v2"
_MENTIONS_UI = re.compile(r"\bUI\b")


class TestCase(BaseModel):
    __test__ = False  # not a pytest class

    id: str = Field(pattern=r"^TC-\d{3}$")
    story_id: str = Field(pattern=r"^US-\d{2}$")
    criterion_id: str = Field(pattern=r"^AC-\d{2}\.\d+$")
    title: str
    type: Literal["api", "ui"]
    priority: Literal["high", "medium", "low"]
    steps: list[str]
    expected: str


class TestPlan(BaseModel):
    __test__ = False

    cases: list[TestCase] = Field(min_length=1)

    def by_story(self, kind: str = "api") -> dict[str, list[TestCase]]:
        grouped: dict[str, list[TestCase]] = {}
        for case in self.cases:
            if case.type == kind:
                grouped.setdefault(case.story_id, []).append(case)
        return grouped

    def uncovered(self, stories: StorySet) -> list[str]:
        covered = {c.criterion_id for c in self.cases}
        return sorted(set(stories.criteria) - covered)

    def missing_ui(self, stories: StorySet) -> list[str]:
        """Criteria that talk about the UI but have no "ui" case."""
        with_ui = {c.criterion_id for c in self.cases if c.type == "ui"}
        return sorted(
            ac.id
            for ac in stories.criteria.values()
            if _MENTIONS_UI.search(ac.text) and ac.id not in with_ui
        )


async def plan_tests(
    client: LLMClient,
    budget: Budget,
    stories: StorySet,
    openapi_text: str,
    *,
    repair_coverage: bool = True,
) -> AgentResult[TestPlan]:
    user = "\n\n".join(
        [
            quote("user stories", stories.as_text()),
            quote("openapi", openapi_text),
            "Write the test plan now.",
        ]
    )
    result = await run_agent(
        name="planner",
        client=client,
        budget=budget,
        system=load_prompt(PROMPT_VERSION),
        user=user,
        output_model=TestPlan,
    )
    _drop_unknown(result.output, stories)
    missing = result.output.uncovered(stories)
    missing_ui = [c for c in result.output.missing_ui(stories) if c not in missing]
    if (missing or missing_ui) and repair_coverage:
        # Coverage is checked by code, not trusted: ask once for what is missing.
        asks = []
        if missing:
            asks.append(
                "These acceptance criteria have no test case yet: " + ", ".join(missing) + "."
            )
        if missing_ui:
            asks.append(
                'These criteria describe the web UI but have no "ui" case: '
                + ", ".join(missing_ui)
                + '. Add one "ui" case for each.'
            )
        extra = await run_agent(
            name="planner",
            client=client,
            budget=budget,
            system=load_prompt(PROMPT_VERSION),
            user="\n\n".join(
                [
                    quote("user stories", stories.as_text()),
                    quote("openapi", openapi_text),
                    *asks,
                    "Write test cases for these only, numbered from "
                    f"TC-{len(result.output.cases) + 1:03d}.",
                ]
            ),
            output_model=TestPlan,
        )
        _drop_unknown(extra.output, stories)
        wanted = set(missing) | set(missing_ui)
        result.output.cases += [c for c in extra.output.cases if c.criterion_id in wanted]
        result.usage = result.usage + extra.usage
        result.cost_usd += extra.cost_usd
    _renumber(result.output)
    return result


def _drop_unknown(plan: TestPlan, stories: StorySet) -> None:
    """Hallucinated criteria are dropped rather than trusted."""
    known = set(stories.criteria)
    plan.cases = [c for c in plan.cases if c.criterion_id in known]


def _renumber(plan: TestPlan) -> None:
    """Unique, gap-free ids (TC-001…) whatever the model produced."""
    for index, case in enumerate(plan.cases, start=1):
        case.id = f"TC-{index:03d}"
