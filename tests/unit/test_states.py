from __future__ import annotations

import itertools

import pytest

from proofline.orchestrator.states import (
    ALLOWED,
    PARKED,
    TERMINAL,
    IllegalTransitionError,
    RunState,
    check_transition,
)


def test_every_active_state_can_reach_an_end() -> None:
    def reachable(state: RunState, seen: set[RunState]) -> set[RunState]:
        for nxt in ALLOWED.get(state, frozenset()):
            if nxt not in seen:
                seen.add(nxt)
                reachable(nxt, seen)
        return seen

    for state in RunState:
        if state not in TERMINAL:
            assert reachable(state, set()) & TERMINAL, state


def test_happy_paths() -> None:
    path = [
        RunState.QUEUED,
        RunState.INDEXING,
        RunState.PLANNING,
        RunState.PLAN_REVIEW,
        RunState.EXPLORING,
        RunState.AUTHORING,
        RunState.EXECUTING,
        RunState.TRIAGING,
        RunState.REPORTING,
        RunState.AWAITING_APPROVAL,
        RunState.PUBLISHING,
        RunState.PUBLISHED,
    ]
    for current, nxt in itertools.pairwise(path):
        check_transition(current, nxt)
    check_transition(RunState.PLANNING, RunState.EXPLORING)  # gate 1 is optional
    check_transition(RunState.REPORTING, RunState.COMPLETED)  # nothing to approve
    check_transition(RunState.PUBLISHING, RunState.CLOSED)  # everything rejected


@pytest.mark.parametrize("state", [s for s in RunState if s not in TERMINAL])
@pytest.mark.parametrize("ending", [RunState.FAILED, RunState.CANCELLED, RunState.STOPPED])
def test_any_active_or_parked_state_can_end(state: RunState, ending: RunState) -> None:
    check_transition(state, ending)


def test_no_skipping_and_no_way_back() -> None:
    with pytest.raises(IllegalTransitionError):
        check_transition(RunState.QUEUED, RunState.EXECUTING)
    with pytest.raises(IllegalTransitionError):
        check_transition(RunState.EXECUTING, RunState.PLANNING)
    with pytest.raises(IllegalTransitionError):
        check_transition(RunState.AWAITING_APPROVAL, RunState.PUBLISHED)  # must publish first


@pytest.mark.parametrize("state", sorted(TERMINAL))
def test_terminal_states_are_final(state: RunState) -> None:
    with pytest.raises(IllegalTransitionError, match="already"):
        check_transition(state, RunState.FAILED)


def test_parked_states_wait_for_humans() -> None:
    assert {RunState.PLAN_REVIEW, RunState.AWAITING_APPROVAL} == PARKED
    assert not PARKED & TERMINAL
