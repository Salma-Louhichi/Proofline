"""Triage Analyst and Bug Reporter: the two agents that reason about a failure."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from proofline.agents.base import AgentResult, Tool, load_prompt, quote, run_agent

if TYPE_CHECKING:
    from collections.abc import Sequence

    from proofline.llm.budget import Budget
    from proofline.llm.client import LLMClient

TRIAGE_PROMPT = "triage.v3"
REPORTER_PROMPT = "reporter.v2"
TRIAGE_TOOLS = frozenset({"search_specs", "get_story", "get_openapi"})
HUMAN_THRESHOLD = 0.7


class Verdict(BaseModel):
    kind: Literal["product_bug", "test_bug"]
    confidence: float = Field(ge=0, le=1)
    summary: str
    expected: str = ""
    observed: str = ""
    evidence: str = ""


class BugDraft(BaseModel):
    title: str = Field(max_length=120)
    severity: Literal["critical", "major", "minor"]
    steps: list[str] = Field(min_length=1)
    expected: str
    actual: str
    notes: str = ""
    duplicate_of: int | None = None


class FailureContext(BaseModel):
    """Everything the analyst and reporter see about one failure."""

    run_id: str
    node_id: str
    case: dict[str, object] | None = None
    criterion: str = ""
    story: str = ""
    test_source: str = ""
    message: str = ""
    details: str = ""
    reruns: str = ""
    requests: str = ""  # recorded by the sandbox: what was sent and answered
    attachments: list[str] = Field(default_factory=list)

    def as_prompt(self) -> str:
        parts = [
            quote("failing test", self.node_id),
            quote("acceptance criterion", self.criterion or "unknown"),
            quote("user story", self.story or "unknown"),
            quote("test case", str(self.case or {})),
            quote("test module source", self.test_source[:12000]),
            quote("failure message", self.message[:2000]),
            quote("failure details", self.details[-4000:]),
        ]
        if self.requests:
            parts.append(quote("recorded requests", self.requests[:6000]))
        if self.reruns:
            parts.append(quote("reruns", self.reruns))
        return "\n\n".join(parts)


async def analyse(
    *, client: LLMClient, budget: Budget, context: FailureContext, tools: Sequence[Tool]
) -> AgentResult[Verdict]:
    unknown = {t.spec.name for t in tools} - TRIAGE_TOOLS
    if unknown:
        raise ValueError(f"tools not allowed for the Triage Analyst: {sorted(unknown)}")
    return await run_agent(
        name="triage",
        client=client,
        budget=budget,
        system=load_prompt(TRIAGE_PROMPT),
        user=context.as_prompt() + "\n\nDecide now.",
        output_model=Verdict,
        tools=tools,
    )


async def draft_report(
    *,
    client: LLMClient,
    budget: Budget,
    context: FailureContext,
    verdict: Verdict,
    existing: dict[int, str] | None = None,
) -> AgentResult[BugDraft]:
    """``existing`` maps already drafted report ids to "title: actual" summaries."""
    drafted = "\n".join(f"#{i}: {text}" for i, text in (existing or {}).items()) or "none"
    user = "\n\n".join(
        [
            context.as_prompt(),
            quote("triage verdict", verdict.model_dump_json(indent=1)),
            quote("reports already drafted in this run", drafted),
            "Write the bug report now.",
        ]
    )
    return await run_agent(
        name="reporter",
        client=client,
        budget=budget,
        system=load_prompt(REPORTER_PROMPT),
        user=user,
        output_model=BugDraft,
    )


def render_bug_body(
    draft: BugDraft, verdict: Verdict, context: FailureContext, criterion_id: str | None
) -> str:
    """Markdown body, assembled by code so every report has the same shape."""
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(draft.steps, start=1))
    lines = [
        f"**Requirement:** {criterion_id or 'unknown'} — {context.criterion}",
        "",
        "## Steps to reproduce",
        steps,
        "",
        "## Expected",
        draft.expected,
        "",
        "## Actual",
        draft.actual,
        "",
        "## Evidence",
        f"- Failing test: `{context.node_id}`",
        f"- Assertion: `{' '.join(context.message.split())[:300]}`",
        f"- Reruns: {context.reruns or 'n/a'}",
        f"- Triage: {verdict.summary} (confidence {verdict.confidence:.2f})",
    ]
    if context.attachments:
        lines += ["", "## Attachments", *[f"- `{a}`" for a in context.attachments]]
    if draft.notes:
        lines += ["", "## Notes", draft.notes]
    lines += [
        "",
        f"_Found by Proofline run `{context.run_id}`; approved by a human before filing._",
    ]
    return "\n".join(lines)
