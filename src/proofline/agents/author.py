"""Test Author: test cases -> pytest API test modules, checked in the sandbox.

The author may *collect* its tests (syntax, imports, fixtures) but never sees
whether they pass. That is deliberate: a model that can run its tests against a
buggy app tends to "fix" the assertions until they pass, hiding the bug.
Pass/fail is judged later, by execution and triage (ADR-004).

Its tools come from MCP servers: runner-mcp in ``author`` mode (``write_test``,
``check_tests``) and specs-mcp (``search_specs``, ``get_story``, ``get_openapi``).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from proofline.agents.base import AgentResult, Tool, load_prompt, quote, run_agent

if TYPE_CHECKING:
    from collections.abc import Sequence

    from proofline.agents.planner import TestCase
    from proofline.llm.budget import Budget
    from proofline.llm.client import LLMClient

PROMPT_VERSION = "author.v2"
UI_PROMPT_VERSION = "author-ui.v1"
TOOL_NAMES = frozenset({"write_test", "check_tests", "search_specs", "get_story", "get_openapi"})


class AuthoredFile(BaseModel):
    path: str
    case_ids: list[str]


class AuthoredTests(BaseModel):
    files: list[AuthoredFile] = Field(min_length=1)
    notes: str = ""


async def author_tests(
    *,
    client: LLMClient,
    budget: Budget,
    cases: list[TestCase],
    story_text: str,
    openapi_text: str,
    test_data: str,
    tools: Sequence[Tool],
    sitemap_text: str | None = None,
) -> AgentResult[AuthoredTests]:
    """API tests by default; UI tests (Playwright, page objects) when a site map is given."""
    unknown = {t.spec.name for t in tools} - TOOL_NAMES
    if unknown:
        raise ValueError(f"tools not allowed for the Test Author: {sorted(unknown)}")
    context = (
        quote("site map", sitemap_text) if sitemap_text is not None
        else quote("openapi", openapi_text)
    )  # fmt: skip
    user = "\n\n".join(
        [
            quote("test data", test_data),
            quote("user story", story_text),
            context,
            quote("test cases", json.dumps([c.model_dump() for c in cases], indent=1)),
            "Write the tests for these cases now.",
        ]
    )
    return await run_agent(
        name="author-ui" if sitemap_text is not None else "author",
        client=client,
        budget=budget,
        system=load_prompt(UI_PROMPT_VERSION if sitemap_text is not None else PROMPT_VERSION),
        user=user,
        output_model=AuthoredTests,
        tools=tools,
    )
