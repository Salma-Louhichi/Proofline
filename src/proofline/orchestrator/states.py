"""Run states and the transitions allowed between them.

```
queued → indexing → planning → [plan_review] → exploring → authoring → executing → triaging
       → reporting → awaiting_approval → publishing → published | closed
                   ↘ completed (nothing to approve)
```

Any active or parked state can also end in failed, cancelled or stopped.
*Parked* states wait for a human: no worker holds them, and the API moves them on.
"""

from __future__ import annotations

from enum import StrEnum


class RunState(StrEnum):
    QUEUED = "queued"
    INDEXING = "indexing"  # requirements chunked and embedded (cached per corpus)
    PLANNING = "planning"
    PLAN_REVIEW = "plan_review"  # gate 1 (optional): a human approves or edits the plan
    EXPLORING = "exploring"  # the Explorer maps the UI (skipped when no UI cases)
    AUTHORING = "authoring"
    EXECUTING = "executing"
    TRIAGING = "triaging"  # reruns, verdicts, repairs, bug reports
    REPORTING = "reporting"
    AWAITING_APPROVAL = "awaiting_approval"  # gate 2: bug reports and the test PR
    PUBLISHING = "publishing"  # approved items are filed through tracker-mcp
    PUBLISHED = "published"
    CLOSED = "closed"  # every item rejected; reasons are stored
    COMPLETED = "completed"  # nothing needed approval
    FAILED = "failed"  # an unexpected error; the reason is stored
    CANCELLED = "cancelled"  # a human asked to stop
    STOPPED = "stopped"  # a budget cap was hit


TERMINAL = frozenset(
    {
        RunState.PUBLISHED, RunState.CLOSED, RunState.COMPLETED,
        RunState.FAILED, RunState.CANCELLED, RunState.STOPPED,
    }
)  # fmt: skip
PARKED = frozenset({RunState.PLAN_REVIEW, RunState.AWAITING_APPROVAL})

ALLOWED: dict[RunState, frozenset[RunState]] = {
    RunState.QUEUED: frozenset({RunState.INDEXING}),
    RunState.INDEXING: frozenset({RunState.PLANNING}),
    RunState.PLANNING: frozenset({RunState.PLAN_REVIEW, RunState.EXPLORING}),
    RunState.PLAN_REVIEW: frozenset({RunState.EXPLORING}),
    RunState.EXPLORING: frozenset({RunState.AUTHORING}),
    RunState.AUTHORING: frozenset({RunState.EXECUTING}),
    RunState.EXECUTING: frozenset({RunState.TRIAGING}),
    RunState.TRIAGING: frozenset({RunState.REPORTING}),
    RunState.REPORTING: frozenset({RunState.AWAITING_APPROVAL, RunState.COMPLETED}),
    RunState.AWAITING_APPROVAL: frozenset({RunState.PUBLISHING}),
    RunState.PUBLISHING: frozenset({RunState.PUBLISHED, RunState.CLOSED}),
}
_ENDINGS = frozenset({RunState.FAILED, RunState.CANCELLED, RunState.STOPPED})


class IllegalTransitionError(ValueError):
    pass


def check_transition(current: RunState, target: RunState) -> None:
    if current in TERMINAL:
        raise IllegalTransitionError(f"run is already {current}")
    if target in ALLOWED.get(current, frozenset()) or target in _ENDINGS:
        return
    raise IllegalTransitionError(f"cannot go from {current} to {target}")
