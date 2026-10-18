"""`one_of` and `frequency` select components by deterministic weighted round-robin.

The tests drive the production selection step and weight check on inline
integer weights and state.
"""

from __future__ import annotations

from collections import Counter

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aratest.generators._combinators import checked_weights, weighted_round_robin_step

_WEIGHTS = st.lists(st.integers(min_value=1, max_value=12), min_size=1, max_size=5).map(tuple)


def _schedule(
    weights: tuple[int, ...], calls: int, current: tuple[int, ...] | None = None
) -> tuple[list[int], tuple[int, ...]]:
    """The positions selected by `calls` steps from `current`, and the state after them."""

    state = (0,) * len(weights) if current is None else current
    selected: list[int] = []
    for _ in range(calls):
        position, state = weighted_round_robin_step(weights, state)
        selected.append(position)
    return selected, state


@given(weights=_WEIGHTS, cycles=st.integers(min_value=1, max_value=4))
def test_every_full_cycle_selects_each_component_in_proportion_to_its_weight(
    weights: tuple[int, ...], cycles: int
) -> None:
    selected, state = _schedule(weights, cycles * sum(weights))
    counts = Counter(selected)
    assert [counts[position] for position in range(len(weights))] == [
        cycles * weight for weight in weights
    ]
    assert state == (0,) * len(weights)


@given(
    components=st.integers(min_value=1, max_value=5),
    weight=st.integers(min_value=1, max_value=4),
    cycles=st.integers(min_value=1, max_value=3),
)
def test_equal_weights_select_positions_in_input_order(
    components: int, weight: int, cycles: int
) -> None:
    selected, _ = _schedule((weight,) * components, cycles * components)
    assert selected == list(range(components)) * cycles


@pytest.mark.parametrize(
    ("weights", "expected"),
    [
        ((2, 1), [0, 1, 0]),
        ((1, 2), [1, 0, 1]),
        ((5, 1, 1), [0, 0, 1, 0, 2, 0, 0]),
        ((3, 3, 1), [0, 1, 2, 0, 1, 0, 1]),
    ],
)
def test_one_cycle_interleaves_heavier_components(
    weights: tuple[int, ...], expected: list[int]
) -> None:
    assert _schedule(weights, sum(weights))[0] == expected


@given(
    weights=_WEIGHTS,
    done=st.integers(min_value=0, max_value=30),
    remaining=st.integers(min_value=0, max_value=30),
)
def test_scheduling_continues_from_the_advanced_state(
    weights: tuple[int, ...], done: int, remaining: int
) -> None:
    # A component that raises leaves the combinator in exactly this advanced
    # state: the next call continues the schedule, with no retry or fallback.
    uninterrupted, _ = _schedule(weights, done + remaining)
    _, advanced = _schedule(weights, done)
    resumed, _ = _schedule(weights, remaining, advanced)
    assert resumed == uninterrupted[done:]


def test_selection_uses_exact_integer_weights() -> None:
    # As floats both weights round to 2**53, a tie the first position would win.
    weights = checked_weights([2**53, 2**53 + 1])
    assert weighted_round_robin_step(weights, (0, 0))[0] == 1


@given(weights=st.lists(st.integers(min_value=1, max_value=10**30), min_size=1, max_size=5))
def test_positive_int_weights_are_accepted_unchanged(weights: list[int]) -> None:
    assert checked_weights(weights) == tuple(weights)


@pytest.mark.parametrize(
    "bad",
    [0, -1, -(2**60), True, False, 1.0, 2.5, float("inf"), "1", None],
)
@pytest.mark.parametrize("position", [0, 2])
def test_a_weight_that_is_not_a_positive_int_is_rejected(bad: object, position: int) -> None:
    weights: list[object] = [3, 2**60, 1]
    weights[position] = bad
    with pytest.raises(ValueError):
        checked_weights(weights)


def test_no_weights_is_rejected() -> None:
    with pytest.raises(ValueError):
        checked_weights([])
