"""A run as it happens: the stages reached, the time each took, and what is going
on now, in plain words. The run page renders it; ``signature`` tells the page's
script when something changed, so it only redraws then.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from proofline.agents.planner import TestPlan
from proofline.orchestrator.states import PARKED, TERMINAL, RunState

if TYPE_CHECKING:
    from proofline.storage.models import Run
    from proofline.storage.repo import Repository

S = RunState


@dataclass(frozen=True)
class Stage:
    key: str
    label: str
    states: frozenset[RunState]
    about: str


STAGES = [
    Stage("plan", "Plan", frozenset({S.QUEUED, S.INDEXING, S.PLANNING}),
          "Every acceptance criterion becomes test cases, with the API operations it needs."),
    Stage("review", "Your plan review", frozenset({S.PLAN_REVIEW}),
          "You approve the plan before any test is written."),
    Stage("explore", "Explore", frozenset({S.EXPLORING}),
          "A browser agent walks the app's pages to learn its real buttons and labels."),
    Stage("write", "Write", frozenset({S.AUTHORING}),
          "Agents write API and browser tests, story by story, and check that they load."),
    Stage("run", "Run", frozenset({S.EXECUTING}),
          "The tests run in a sealed sandbox that can reach your application only."),
    Stage("triage", "Triage", frozenset({S.TRIAGING}),
          "Each failure is rerun three times, then sorted: real bug, broken test, flaky "
          "test or environment problem."),
    Stage("report", "Report", frozenset({S.REPORTING}),
          "Bug reports and the test pull request are drafted with their evidence."),
    Stage("decide", "Your decision", frozenset({S.AWAITING_APPROVAL, S.PUBLISHING}),
          "You approve or reject each report; only approved ones are filed."),
]  # fmt: skip
_STAGE_OF = {state: stage.key for stage in STAGES for state in stage.states}


@dataclass
class Step:
    key: str
    label: str
    about: str
    status: str = "todo"  # todo | now | done | skipped
    seconds: float | None = None


@dataclass
class Live:
    state: str
    running: bool
    parked: bool
    finished: bool
    headline: str
    detail: str
    steps: list[Step] = field(default_factory=list)
    started: datetime | None = None
    elapsed_s: float = 0.0
    signature: str = ""


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


async def live_state(repo: Repository, run: Run, *, now: datetime | None = None) -> Live:
    now = now or datetime.now(UTC)
    state = RunState(run.state)
    events = [e for e in await repo.events(run.id) if e.kind == "transition"]
    entered: dict[str, datetime] = {}
    for event in events:
        key = _STAGE_OF.get(RunState(event.to_state)) if event.to_state else None
        if key and key not in entered:
            entered[key] = _aware(event.at)
    created = _aware(run.created_at)
    entered.setdefault("plan", created)
    current = _STAGE_OF.get(state)
    finished = state in TERMINAL
    end = _aware(run.finished_at) if run.finished_at else now

    steps: list[Step] = []
    keys = [s.key for s in STAGES]
    reached = [k for k in keys if k in entered]
    last_reached = keys.index(reached[-1]) if reached else 0
    for index, stage in enumerate(STAGES):
        step = Step(stage.key, stage.label, stage.about)
        if stage.key in entered:
            later = [entered[k] for k in keys[index + 1 :] if k in entered]
            stop = min(later) if later else end
            step.seconds = max(0.0, (stop - entered[stage.key]).total_seconds())
            step.status = "now" if stage.key == current and not finished else "done"
        elif index < last_reached:
            step.status = "skipped"
        steps.append(step)
    # Exploration that did not happen (no UI tests, or no browser here) is skipped,
    # not "done in 0s".
    explored = [e.detail.get("explored") for e in events if e.to_state == S.AUTHORING]
    if explored and explored[0] is False:
        for step in steps:
            if step.key == "explore":
                step.status, step.seconds = "skipped", None
    # Optional gates only show when they happen.
    steps = [s for s in steps if not (s.key == "review" and s.status in ("todo", "skipped"))]

    headline, detail = await _explain(repo, run, state)
    progress = f"{state}|{detail}|{run.llm_calls}"
    return Live(
        state=str(state),
        running=not finished and state not in PARKED,
        parked=state in PARKED,
        finished=finished,
        headline=headline,
        detail=detail,
        steps=steps,
        started=created,
        elapsed_s=max(0.0, (end - created).total_seconds()),
        signature=hashlib.sha256(progress.encode()).hexdigest()[:16],
    )


async def _explain(repo: Repository, run: Run, state: RunState) -> tuple[str, str]:
    """What is going on, for a person who has never seen a run."""
    plan = TestPlan.model_validate(run.plan) if run.plan else None
    summary = (run.execution or {}).get("summary") or {}
    if state in (S.QUEUED,):
        return ("Waiting for a worker", "The run starts as soon as a worker is free.")
    if state is S.INDEXING:
        return (
            "Reading your requirements",
            "Your user stories and API document are split up and indexed for search.",
        )
    if state is S.PLANNING:
        return (
            "Planning the tests",
            "The planner reads each acceptance criterion and decides which tests prove it.",
        )
    if state is S.PLAN_REVIEW:
        n = len(plan.cases) if plan else 0
        return (
            "Your turn: review the plan",
            f"{n} test cases are planned. Approve them below, or reject to stop the run.",
        )
    if state is S.EXPLORING:
        return (
            "Exploring the interface",
            "A browser agent is opening your app's pages and noting what a user can click.",
        )
    if state is S.AUTHORING:
        total = len(plan.by_story("api")) + len(plan.by_story("ui")) if plan else 0
        done = sum(1 for w in (await repo.story_status(run.id)).values() if w.status == "done")
        return (
            "Writing the tests",
            f"{done} of {total} stories have their tests written and checked.",
        )
    if state is S.EXECUTING:
        n = len(plan.cases) if plan else 0
        return (
            "Running the tests",
            f"About {n} tests are running in the sandbox against your application.",
        )
    if state is S.TRIAGING:
        rows = await repo.failures(run.id)
        sorted_ = sum(1 for f in rows if f.status != "open")
        failed = summary.get("failed", 0) + summary.get("errors", 0)
        return (
            "Sorting the failures",
            f"{failed} tests failed. {sorted_} of {len(rows)} failures are sorted so far; "
            "each is rerun before anyone decides it is a bug.",
        )
    if state is S.REPORTING:
        return ("Writing the report", "The bug reports and the summary are being drafted.")
    if state is S.AWAITING_APPROVAL:
        return (
            "Done: your decision is needed",
            "Read each bug report and the test pull request below, then approve or reject.",
        )
    if state is S.PUBLISHING:
        return ("Filing what you approved", "Approved reports are being filed in the tracker.")
    if state is S.FAILED:
        return ("The run failed", run.stop_reason or "An unexpected error stopped the run.")
    if state is S.STOPPED:
        return ("The run hit a limit", run.stop_reason or "A cost or time limit stopped the run.")
    if state is S.CANCELLED:
        return ("The run was cancelled", run.stop_reason or "Someone stopped the run.")
    passed = summary.get("passed", 0)
    total = summary.get("total", 0)
    known = sum(1 for f in await repo.failures(run.id) if f.status == "known")
    if known:
        return (
            "Finished: reported bugs still fail",
            f"{passed} of {total} tests passed. {known} failure(s) match bugs already reported.",
        )
    return (
        "The run is finished",
        f"{passed} of {total} tests passed." if total else "Nothing more to do.",
    )


def duration(seconds: float | None) -> str:
    return "" if seconds is None else _duration(seconds)
