"""A claim holds only when every checked property holds; any violation decides it."""

from __future__ import annotations

import random
from typing import get_args

from hypothesis import given
from hypothesis import strategies as st

from aratest.claims import (
    Holds,
    Inconclusive,
    NoVerdict,
    NoVerdictReason,
    Outcome,
    Violated,
    Witness,
    claim_standing,
)

_VIOLATED: st.SearchStrategy[Outcome] = st.builds(
    Violated,
    witnesses=st.lists(
        st.text(min_size=1, max_size=6).filter(lambda text: text.strip() != ""),
        min_size=1,
        max_size=3,
        unique=True,
    ).map(lambda case_ids: tuple(Witness(case_id=case_id) for case_id in case_ids)),
)
_UNDECIDED: st.SearchStrategy[Outcome] = st.one_of(
    st.just(Inconclusive()),
    st.builds(NoVerdict, reason=st.sampled_from(get_args(NoVerdictReason))),
)
_OUTCOMES: st.SearchStrategy[Outcome] = st.one_of(st.just(Holds()), _VIOLATED, _UNDECIDED)


@given(st.lists(_OUTCOMES, max_size=8), st.randoms(use_true_random=False))
def test_standing_does_not_depend_on_order(outcomes: list[Outcome], rng: random.Random) -> None:
    shuffled = list(outcomes)
    rng.shuffle(shuffled)
    assert claim_standing(shuffled) == claim_standing(outcomes)


@given(st.lists(_OUTCOMES, max_size=8), _VIOLATED, st.integers(min_value=0))
def test_any_violation_decides_the_claim(
    outcomes: list[Outcome], violated: Outcome, position: int
) -> None:
    index = position % (len(outcomes) + 1)
    assert claim_standing([*outcomes[:index], violated, *outcomes[index:]]) == "violated"


@given(st.lists(_OUTCOMES, max_size=8))
def test_only_a_nonempty_all_holds_sequence_holds(outcomes: list[Outcome]) -> None:
    every_holds = bool(outcomes) and all(isinstance(outcome, Holds) for outcome in outcomes)
    assert (claim_standing(outcomes) == "holds") == every_holds


@given(st.lists(st.one_of(st.just(Holds()), _UNDECIDED), max_size=8), _UNDECIDED)
def test_an_undecided_property_without_a_violation_leaves_the_claim_undecided(
    outcomes: list[Outcome], undecided: Outcome
) -> None:
    assert claim_standing([*outcomes, undecided]) == "undecided"


def test_no_outcomes_is_undecided() -> None:
    assert claim_standing([]) == "undecided"
