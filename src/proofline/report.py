"""Markdown run report: results per test case, requirement coverage, cost."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from proofline.pipeline import RunOutcome, case_id_of, failures
from proofline.runner.models import CaseResult, Outcome

if TYPE_CHECKING:
    from proofline.specs import StorySet

_ICON = {Outcome.PASSED: "✅", Outcome.FAILED: "❌", Outcome.ERROR: "⚠️", Outcome.SKIPPED: "⏭️"}


def _one_line(text: str | None, limit: int = 160) -> str:
    flat = " ".join((text or "").split()).replace("|", "\\|")
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def render(outcome: RunOutcome, stories: StorySet) -> str:
    r = outcome.record
    lines = [
        f"# Proofline run {r.run_id}",
        "",
        f"- Target: `{r.target}` · model `{r.model}` · status **{r.status}**"
        + (f" ({r.stop_reason})" if r.stop_reason else ""),
        f"- Cost: **${r.cost_usd:.4f}** in {r.llm_calls} LLM calls ("
        + ", ".join(f"{a} ${c:.4f}" for a, c in sorted(r.cost_by_agent.items()))
        + ")",
    ]
    if r.finished_at:
        minutes = (r.finished_at - r.started_at).total_seconds() / 60
        lines.append(f"- Duration: {minutes:.1f} min")
    plan, execution = outcome.plan, outcome.execution
    if plan is None:
        return "\n".join(lines) + "\n"
    lines.append(
        f"- Plan: {len(plan.cases)} test cases; tests authored in {len(r.authored_files)} modules"
    )
    if r.author_failures:
        lines.append(f"- Authoring failed for: {', '.join(sorted(r.author_failures))}")

    results: dict[str, list[CaseResult]] = defaultdict(list)
    if execution is not None:
        s = execution.summary
        lines.append(
            f"- Execution: {s.passed} passed, {s.failed} failed, {s.errors} errors, "
            f"{s.skipped} skipped in {s.duration_s:.1f}s"
            + (" · TIMED OUT" if execution.timed_out else "")
            + f" · network violations: {execution.network_violations}"
        )
        for test in execution.cases:
            case_id = case_id_of(test)
            if case_id:
                results[case_id].append(test)

    fails = failures(execution) if execution else []
    lines += ["", f"## Failures ({len(fails)})", ""]
    lines.append(
        "Unconfirmed: each failure is a product bug, a test bug, flakiness or an "
        "environment problem until triage (reruns, then the Triage Analyst) decides."
    )
    lines.append("")
    by_case = {c.id: c for c in plan.cases}
    for test in fails:
        case = by_case.get(case_id_of(test) or "")
        where = f"{case.criterion_id} · {case.title}" if case else "no matching test case"
        lines.append(f"- **{test.node_id}** ({where})  \n  `{_one_line(test.message)}`")

    lines += [
        "",
        "## Requirement coverage",
        "",
        "| Criterion | Cases | Result |",
        "| --- | --- | --- |",
    ]
    covered = 0
    for criterion_id, criterion in stories.criteria.items():
        cases = [c for c in plan.cases if c.criterion_id == criterion_id]
        outcomes = [t.outcome for c in cases for t in results.get(c.id, [])]
        if any(o is Outcome.PASSED for o in outcomes):
            covered += 1
        icons = " ".join(_ICON[o] for o in outcomes) or ("not run" if cases else "**no case**")
        lines.append(f"| {criterion_id} {_one_line(criterion.text, 70)} | {len(cases)} | {icons} |")
    total = len(stories.criteria)
    lines.insert(
        lines.index("## Requirement coverage") + 1,
        f"\n{covered} of {total} acceptance criteria have at least one passing test.",
    )
    return "\n".join(lines) + "\n"
