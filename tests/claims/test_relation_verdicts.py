"""A violation names distinct witnesses, and a decided verdict survives a JSON reload."""

from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from aratest.claims import Decided, Holds, Inconclusive, Violated, Witness

_CASE_IDS = st.text(min_size=1, max_size=8).filter(lambda text: text.strip() != "")
_DETAILS = st.text(max_size=12)


def _witnesses(case_ids: list[str], details: list[str]) -> tuple[Witness, ...]:
    return tuple(
        Witness(case_id=case_id, detail=detail)
        for case_id, detail in zip(case_ids, details, strict=False)
    )


@given(
    case_ids=st.lists(_CASE_IDS, min_size=1, max_size=6, unique=True),
    details=st.lists(_DETAILS, min_size=6, max_size=6),
    basis=st.text(max_size=8),
    note=st.text(max_size=12),
    statistic=st.none() | st.floats(allow_nan=False, allow_infinity=False),
)
def test_a_violation_with_distinct_witnesses_survives_a_json_reload(
    case_ids: list[str], details: list[str], basis: str, note: str, statistic: float | None
) -> None:
    witnesses = _witnesses(case_ids, details)
    decided = Decided(
        outcome=Violated(witnesses=witnesses), basis=basis, note=note, statistic=statistic
    )

    reloaded = Decided.model_validate_json(decided.model_dump_json())

    assert reloaded == decided
    assert isinstance(reloaded.outcome, Violated)
    assert [w.case_id for w in reloaded.outcome.witnesses] == case_ids


@given(
    case_ids=st.lists(_CASE_IDS, min_size=1, max_size=6, unique=True),
    details=st.lists(_DETAILS, min_size=7, max_size=7),
    repeated=st.integers(min_value=0),
    position=st.integers(min_value=0),
)
def test_a_repeated_case_cannot_witness_one_violation(
    case_ids: list[str], details: list[str], repeated: int, position: int
) -> None:
    with_repeat = list(case_ids)
    with_repeat.insert(position % (len(case_ids) + 1), case_ids[repeated % len(case_ids)])

    with pytest.raises(ValidationError):
        Violated(witnesses=_witnesses(with_repeat, details))


def test_a_violation_without_witnesses_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Violated(witnesses=())


@pytest.mark.parametrize("outcome", [Holds(), Inconclusive()])
def test_holds_and_inconclusive_survive_a_json_reload(outcome: Holds | Inconclusive) -> None:
    decided = Decided(outcome=outcome, basis="all_cases", statistic=0.5)

    assert Decided.model_validate_json(decided.model_dump_json()) == decided


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_a_non_finite_statistic_is_rejected(bad: float) -> None:
    with pytest.raises(ValidationError):
        Decided(outcome=Inconclusive(), basis="numerical_range", statistic=bad)
