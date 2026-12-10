"""Markdown run report: results per test case, requirement coverage, cost."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from proofline.runner.models import CaseResult, Outcome, SandboxResult

if TYPE_CHECKING:
    from datetime import datetime

    from proofline.agents.planner import TestPlan
    from proofline.specs import StorySet
    from proofline.storage.models import BugReport, Failure

_ICON = {Outcome.PASSED: "✅", Outcome.FAILED: "❌", Outcome.ERROR: "⚠️", Outcome.SKIPPED: "⏭️"}
_CASE_IN_NAME = re.compile(r"test_tc(\d{3})", re.IGNORECASE)


@dataclass
class ReportData:
    run_id: str
    target: str
    model: str
    state: str
    stop_reason: str | None = None
    cost_usd: float = 0.0
    cost_by_agent: dict[str, float] = field(default_factory=dict)
    llm_calls: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    plan: TestPlan | None = None
    files: list[str] = field(default_factory=list)
    author_failures: dict[str, str] = field(default_factory=dict)
    execution: SandboxResult | None = None
    failures: list[Failure] = field(default_factory=list)
    bug_reports: list[BugReport] = field(default_factory=list)


def case_id_of(test: CaseResult) -> str | None:
    match = _CASE_IN_NAME.search(test.name)
    return f"TC-{match.group(1)}" if match else None


def failures(execution: SandboxResult) -> list[CaseResult]:
    return [c for c in execution.cases if c.outcome in (Outcome.FAILED, Outcome.ERROR)]


def _one_line(text: str | None, limit: int = 160) -> str:
    flat = " ".join((text or "").split()).replace("|", "\\|")
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def render(data: ReportData, stories: StorySet) -> str:
    lines = [
        f"# Proofline run {data.run_id}",
        "",
        f"- Target: `{data.target}` · model `{data.model}` · status **{data.state}**"
        + (f" ({data.stop_reason})" if data.stop_reason else ""),
        f"- Cost: **${data.cost_usd:.4f}** in {data.llm_calls} LLM calls ("
        + ", ".join(f"{a} ${c:.4f}" for a, c in sorted(data.cost_by_agent.items()))
        + ")",
    ]
    if data.started_at and data.finished_at:
        minutes = (data.finished_at - data.started_at).total_seconds() / 60
        lines.append(f"- Duration: {minutes:.1f} min")
    plan, execution = data.plan, data.execution
    if plan is None:
        return "\n".join(lines) + "\n"
    lines.append(
        f"- Plan: {len(plan.cases)} test cases; tests authored in {len(data.files)} modules"
    )
    if data.author_failures:
        lines.append(f"- Authoring failed for: {', '.join(sorted(data.author_failures))}")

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
    by_case = {c.id: c for c in plan.cases}
    if data.failures:
        lines += _triage_section(data)
    else:
        lines += ["", f"## Failures ({len(fails)})", ""]
        for test in fails:
            case = by_case.get(case_id_of(test) or "")
            where = f"{case.criterion_id} · {case.title}" if case else "no matching test case"
            lines.append(f"- **{test.node_id}** ({where})  \n  `{_one_line(test.message)}`")

    repaired = {f.node_id for f in data.failures if f.status == "repaired"}

    def passed(test: CaseResult) -> bool:
        return test.outcome is Outcome.PASSED or test.node_id in repaired

    def cell(test: CaseResult) -> str:
        icon = _ICON[Outcome.PASSED if passed(test) else test.outcome]
        note = " (repaired)" if test.node_id in repaired else ""
        return f"{icon} `{test.name.split('[')[0]}`{note}"

    covered = 0
    rows = []
    bugs_by_criterion: dict[str, list[str]] = defaultdict(list)
    for bug in data.bug_reports:
        if bug.criterion_id:
            bugs_by_criterion[bug.criterion_id].append(f"#{bug.id}")
    for criterion_id, criterion in stories.criteria.items():
        cases = [c for c in plan.cases if c.criterion_id == criterion_id]
        tests = [t for c in cases for t in results.get(c.id, [])]
        if any(passed(t) for t in tests):
            covered += 1
        case_ids = ", ".join(c.id for c in cases) or "**none**"
        test_cells = "<br>".join(cell(t) for t in tests) or ("not run" if cases else "")
        bugs = ", ".join(bugs_by_criterion.get(criterion_id, []))
        label = f"{criterion_id} {_one_line(criterion.text, 60)}"
        rows.append(f"| {label} | {case_ids} | {test_cells} | {bugs} |")
    lines += [
        "",
        "## Traceability matrix",
        "",
        f"{covered} of {len(stories.criteria)} acceptance criteria have at least one passing test.",
        "",
        "| Criterion | Test cases | Tests and outcome | Bug reports |",
        "| --- | --- | --- | --- |",
        *rows,
    ]
    return "\n".join(lines) + "\n"


_STATUS = {
    "confirmed": "confirmed",
    "repaired": "repaired ✅",
    "needs_human": "**needs a human**",
    "open": "open",
    "dismissed": "dismissed",
    "known": "already reported",
}


def _triage_section(data: ReportData) -> list[str]:
    lines = [
        "",
        f"## Triage ({len(data.failures)} failures)",
        "",
        "Each failure was rerun 3 times before any model looked at it; rules decide "
        "flakiness and environment problems, the Triage Analyst decides the rest, and "
        "verdicts below 0.7 confidence go to a human.",
        "",
        "| Test | Verdict | Confidence | Decided by | Status | Repairs |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for f in data.failures:
        confidence = f"{f.confidence:.2f}" if f.confidence is not None else ""
        lines.append(
            f"| `{f.node_id}` | {f.verdict or '?'} | {confidence} | {f.decided_by or ''} | "
            f"{_STATUS.get(f.status, f.status)} | {f.repair_attempts} |"
        )
    if data.bug_reports:
        lines += ["", f"## Bug reports ({len(data.bug_reports)})", ""]
        for bug in data.bug_reports:
            link = f" → {bug.issue_url}" if bug.issue_url else ""
            lines.append(
                f"- **{bug.title}** ({bug.severity}, {bug.criterion_id or '?'}): {bug.status}{link}"
            )
    return lines
