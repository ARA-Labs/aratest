"""The pure-Python Clopper-Pearson interval: coverage of the estimate, symmetry, monotonicity,
and the closed forms at zero and full counts.
"""

from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aratest.catalog.generative import clopper_pearson

_CONFIDENCE = 0.975
_ALPHA = 1 - _CONFIDENCE


@st.composite
def _count_and_n(draw: st.DrawFn) -> tuple[int, int]:
    n = draw(st.integers(1, 500))
    return draw(st.integers(0, n)), n


@given(_count_and_n())
def test_the_interval_contains_the_estimate(count_and_n: tuple[int, int]) -> None:
    count, n = count_and_n

    lower, upper = clopper_pearson(count, n, _CONFIDENCE)

    assert 0.0 <= lower <= count / n <= upper <= 1.0


@given(_count_and_n())
def test_the_lower_bound_mirrors_the_upper_bound_of_the_complement(
    count_and_n: tuple[int, int],
) -> None:
    count, n = count_and_n

    lower, _ = clopper_pearson(count, n, _CONFIDENCE)
    _, complement_upper = clopper_pearson(n - count, n, _CONFIDENCE)

    assert abs(lower - (1 - complement_upper)) <= 1e-12


@given(st.integers(1, 500).flatmap(lambda n: st.tuples(st.integers(0, n - 1), st.just(n))))
def test_both_bounds_grow_with_the_count(count_and_n: tuple[int, int]) -> None:
    count, n = count_and_n

    lower, upper = clopper_pearson(count, n, _CONFIDENCE)
    next_lower, next_upper = clopper_pearson(count + 1, n, _CONFIDENCE)

    assert lower <= next_lower
    assert upper <= next_upper


@given(st.integers(1, 500))
def test_the_bounds_at_zero_and_full_counts_have_closed_forms(n: int) -> None:
    lower_at_zero, upper_at_zero = clopper_pearson(0, n, _CONFIDENCE)
    lower_at_full, upper_at_full = clopper_pearson(n, n, _CONFIDENCE)

    assert (lower_at_zero, upper_at_full) == (0.0, 1.0)
    assert abs(upper_at_zero - (1 - (_ALPHA / 2) ** (1 / n))) <= 1e-12
    assert abs(lower_at_full - (_ALPHA / 2) ** (1 / n)) <= 1e-12


@given(_count_and_n(), st.floats(0.01, 0.99))
def test_a_wider_confidence_never_narrows_the_interval(
    count_and_n: tuple[int, int], confidence: float
) -> None:
    count, n = count_and_n
    wider = min(0.999, confidence + 0.005)

    lower, upper = clopper_pearson(count, n, confidence)
    wide_lower, wide_upper = clopper_pearson(count, n, wider)

    assert wide_lower <= lower and upper <= wide_upper


@pytest.mark.parametrize(
    ("count", "n", "confidence"),
    [
        (0, 0, _CONFIDENCE),
        (1, -3, _CONFIDENCE),
        (-1, 5, _CONFIDENCE),
        (6, 5, _CONFIDENCE),
        (1, 5, 0.0),
        (1, 5, 1.0),
        (1, 5, math.nan),
        (True, 5, _CONFIDENCE),
    ],
)
def test_invalid_counts_and_confidences_are_refused(count: int, n: int, confidence: float) -> None:
    with pytest.raises(ValueError):
        clopper_pearson(count, n, confidence)
