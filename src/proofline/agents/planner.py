"""Test Planner: user stories + OpenAPI -> a risk-ranked test plan."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from proofline.agents.base import AgentResult, load_prompt, quote, run_agent

if TYPE_CHECKING:
    from proofline.llm.budget import Budget
    from proofline.llm.client import LLMClient
    from proofline.specs import StorySet

PROMPT_VERSION = "planner.v1"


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


async def plan_tests(
    client: LLMClient, budget: Budget, stories: StorySet, openapi_text: str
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
    unknown = {c.criterion_id for c in result.output.cases} - set(stories.criteria)
    if unknown:
        # Hallucinated criteria are dropped rather than trusted.
        result.output.cases = [c for c in result.output.cases if c.criterion_id not in unknown]
    return result
