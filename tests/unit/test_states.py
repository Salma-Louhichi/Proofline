from __future__ import annotations

import pytest

from proofline.orchestrator.states import (
    FORWARD,
    TERMINAL,
    IllegalTransitionError,
    RunState,
    check_transition,
)


def test_forward_path_is_complete() -> None:
    state, path = RunState.QUEUED, [RunState.QUEUED]
    while state in FORWARD:
        state = FORWARD[state]
        path.append(state)
    assert path[-1] is RunState.COMPLETED
    assert len(path) == 7


@pytest.mark.parametrize("state", [s for s in RunState if s not in TERMINAL])
@pytest.mark.parametrize("ending", [RunState.FAILED, RunState.CANCELLED, RunState.STOPPED])
def test_any_active_state_can_end(state: RunState, ending: RunState) -> None:
    check_transition(state, ending)


def test_no_skipping_and_no_way_back() -> None:
    with pytest.raises(IllegalTransitionError):
        check_transition(RunState.QUEUED, RunState.EXECUTING)
    with pytest.raises(IllegalTransitionError):
        check_transition(RunState.EXECUTING, RunState.PLANNING)


@pytest.mark.parametrize("state", sorted(TERMINAL))
def test_terminal_states_are_final(state: RunState) -> None:
    with pytest.raises(IllegalTransitionError, match="already"):
        check_transition(state, RunState.FAILED)
