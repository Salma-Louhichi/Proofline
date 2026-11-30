"""Run states and the transitions allowed between them.

Later milestones insert states (INDEXING, TRIAGING, AWAITING_APPROVAL); the
rules below stay the same: one forward path, and any
non-terminal state can end in FAILED, CANCELLED or STOPPED.
"""

from __future__ import annotations

from enum import StrEnum


class RunState(StrEnum):
    QUEUED = "queued"
    PLANNING = "planning"
    EXPLORING = "exploring"  # the Explorer maps the UI (skipped when no UI cases)
    AUTHORING = "authoring"
    EXECUTING = "executing"
    REPORTING = "reporting"
    COMPLETED = "completed"
    FAILED = "failed"  # an unexpected error; the reason is stored
    CANCELLED = "cancelled"  # a human asked to stop
    STOPPED = "stopped"  # a budget cap was hit


TERMINAL = frozenset({RunState.COMPLETED, RunState.FAILED, RunState.CANCELLED, RunState.STOPPED})
FORWARD: dict[RunState, RunState] = {
    RunState.QUEUED: RunState.PLANNING,
    RunState.PLANNING: RunState.EXPLORING,
    RunState.EXPLORING: RunState.AUTHORING,
    RunState.AUTHORING: RunState.EXECUTING,
    RunState.EXECUTING: RunState.REPORTING,
    RunState.REPORTING: RunState.COMPLETED,
}
_ENDINGS = frozenset({RunState.FAILED, RunState.CANCELLED, RunState.STOPPED})


class IllegalTransitionError(ValueError):
    pass


def check_transition(current: RunState, target: RunState) -> None:
    if current in TERMINAL:
        raise IllegalTransitionError(f"run is already {current}")
    if target is FORWARD.get(current) or target in _ENDINGS:
        return
    raise IllegalTransitionError(f"cannot go from {current} to {target}")
