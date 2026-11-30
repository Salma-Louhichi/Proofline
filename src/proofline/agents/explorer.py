"""Explorer: walks the running app in a browser (Playwright MCP) and records a site map.

The site map holds roles and accessible names, never CSS selectors, so the UI
tests written from it survive markup changes (the plan's answer to brittle UI
tests).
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

PROMPT_VERSION = "explorer.v1"
# Read and interact; no script evaluation, uploads, network inspection or tabs.
TOOL_NAMES = frozenset(
    {
        "browser_navigate", "browser_navigate_back", "browser_snapshot", "browser_click",
        "browser_type", "browser_fill_form", "browser_select_option", "browser_press_key",
        "browser_wait_for", "browser_hover",
    }
)  # fmt: skip


class Element(BaseModel):
    role: str
    name: str
    note: str = ""


class PageInfo(BaseModel):
    route: str
    title: str = ""
    requires_login: bool = False
    purpose: str = ""
    elements: list[Element] = Field(default_factory=list)
    notes: str = ""


class SiteMap(BaseModel):
    pages: list[PageInfo] = Field(min_length=1)
    flows: list[str] = Field(default_factory=list)
    notes: str = ""

    def as_text(self) -> str:
        lines = []
        for page in self.pages:
            login = " (login required)" if page.requires_login else ""
            lines.append(f"{page.route}{login} — {page.title}: {page.purpose}")
            for el in page.elements:
                note = f" ({el.note})" if el.note else ""
                lines.append(f'  {el.role} "{el.name}"{note}')
            if page.notes:
                lines.append(f"  notes: {page.notes}")
        if self.flows:
            lines += ["Flows:", *[f"  {f}" for f in self.flows]]
        if self.notes:
            lines.append(f"Notes: {self.notes}")
        return "\n".join(lines)


async def explore(
    *,
    client: LLMClient,
    budget: Budget,
    base_url: str,
    test_data: str,
    cases: list[TestCase],
    tools: Sequence[Tool],
) -> AgentResult[SiteMap]:
    unknown = {t.spec.name for t in tools} - TOOL_NAMES
    if unknown:
        raise ValueError(f"tools not allowed for the Explorer: {sorted(unknown)}")
    user = "\n\n".join(
        [
            f"Application base URL: {base_url}",
            quote("test data", test_data),
            quote("ui test cases", json.dumps([c.model_dump() for c in cases], indent=1)),
            "Explore the application now.",
        ]
    )
    return await run_agent(
        name="explorer",
        client=client,
        budget=budget,
        system=load_prompt(PROMPT_VERSION),
        user=user,
        output_model=SiteMap,
        tools=tools,
    )
