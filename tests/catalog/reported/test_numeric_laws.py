"""Numeric votes count members, and conflicting observations remain uncertain."""

from __future__ import annotations

from itertools import permutations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aratest.catalog.reported import (
    NUMERIC_CONSTRAINT,
    NumericBound,
    NumericCase,
    NumericDomain,
    NumericInputs,
    NumericInputsCase,
    NumericMember,
    NumericSelector,
    NumericTerm,
)
from aratest.claims import Binding, Case, Measurement, SourceRef, Violated


@given(st.lists(st.sampled_from([-2, 0, 2]), min_size=3, max_size=3))
def test_conflicting_and_duplicate_observations_obey_commutative_monoid_laws(
    values: list[int],
) -> None:
    domain = NumericDomain(
        unit="u",
        members=(
            NumericMember(
                member_id="m",
                left=NumericTerm(
                    operation="value",
                    operands=(NumericInputs(subject=NumericSelector(metric="m", at={})),),
                ),
            ),
        ),
        predicate=NumericBound(comparator="gt", threshold=0),
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    cases = tuple(
        Case[NumericCase](
            case_id=str(index),
            value=NumericCase(
                member_id="m",
                left=(
                    NumericInputsCase(
                        subject=Measurement(
                            metric="m",
                            at={},
                            value=value,
                            precision=1,
                            source=SourceRef(kind="text", path="r.md", raw=str(value)),
                        )
                    ),
                ),
            ),
        )
        for index, value in enumerate(values)
    )
    states = tuple(NUMERIC_CONSTRAINT.observe(binding, case) for case in cases)
    empty = NUMERIC_CONSTRAINT.empty(domain)
    left, middle, right = states
    assert NUMERIC_CONSTRAINT.combine(left, empty) == left
    assert NUMERIC_CONSTRAINT.combine(empty, left) == left
    assert NUMERIC_CONSTRAINT.combine(left, left) == left
    assert NUMERIC_CONSTRAINT.combine(left, middle) == NUMERIC_CONSTRAINT.combine(middle, left)
    combined = NUMERIC_CONSTRAINT.combine(NUMERIC_CONSTRAINT.combine(left, middle), right)
    assert combined == NUMERIC_CONSTRAINT.combine(left, NUMERIC_CONSTRAINT.combine(middle, right))
    assert hash(combined) == hash(NUMERIC_CONSTRAINT.combine(combined, combined))
    expected = (
        "inconclusive"
        if len(set(values)) != 1 or values[0] == 0
        else "holds"
        if values[0] > 0
        else "violated"
    )
    for order in permutations(states):
        decided = NUMERIC_CONSTRAINT.fold(domain, order)
        assert decided == NUMERIC_CONSTRAINT.decide(domain, combined)
        assert decided.outcome.tag == expected
    assert NUMERIC_CONSTRAINT.fold(domain, (*states, *states)) == NUMERIC_CONSTRAINT.decide(
        domain, combined
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [(2, 2), (-2, -2), (2, -2), (-2, 0)],
)
def test_no_count_decision_is_possible_until_every_declared_member_is_observed(
    first: int, second: int
) -> None:
    domain = NumericDomain(
        unit="u",
        min_pass=1,
        members=tuple(
            NumericMember(
                member_id=row,
                left=NumericTerm(
                    operation="value",
                    operands=(NumericInputs(subject=NumericSelector(metric="m", at={"row": row})),),
                ),
            )
            for row in ("a", "b")
        ),
        predicate=NumericBound(comparator="gt", threshold=0),
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    states = [
        NUMERIC_CONSTRAINT.observe(
            binding,
            Case[NumericCase](
                case_id=str(index),
                value=NumericCase(
                    member_id="a",
                    left=(
                        NumericInputsCase(
                            subject=Measurement(
                                metric="m",
                                at={"row": "a"},
                                value=value,
                                precision=1,
                                source=SourceRef(kind="text", path="r.md", raw=str(value)),
                            )
                        ),
                    ),
                ),
            ),
        )
        for index, value in enumerate((first, second))
    ]
    assert NUMERIC_CONSTRAINT.fold(domain, states).outcome.tag == "inconclusive"


def test_conflicts_cannot_supply_failing_witnesses_and_agreeing_failures_choose_actual_ids() -> (
    None
):
    domain = NumericDomain(
        unit="u",
        members=tuple(
            NumericMember(
                member_id=row,
                left=NumericTerm(
                    operation="value",
                    operands=(NumericInputs(subject=NumericSelector(metric="m", at={"row": row})),),
                ),
            )
            for row in ("a", "b")
        ),
        predicate=NumericBound(comparator="gt", threshold=0),
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    cases = tuple(
        Case[NumericCase](
            case_id=case_id,
            value=NumericCase(
                member_id=row,
                left=(
                    NumericInputsCase(
                        subject=Measurement(
                            metric="m",
                            at={"row": row},
                            value=value,
                            precision=0,
                            source=SourceRef(kind="text", path="r.md", raw=str(value)),
                        )
                    ),
                ),
            ),
        )
        for case_id, row, value in (
            ("z-failure", "a", -1),
            ("a-failure", "a", -2),
            ("conflicted-pass", "b", 1),
            ("conflicted-fail", "b", -1),
        )
    )
    states = tuple(NUMERIC_CONSTRAINT.observe(binding, case) for case in cases)
    result = NUMERIC_CONSTRAINT.fold(domain, states)
    assert isinstance(result.outcome, Violated)
    assert [witness.case_id for witness in result.outcome.witnesses] == ["a-failure"]
    assert result.outcome.witnesses[0].detail == next(iter(states[1].marks)).detail
    assert NUMERIC_CONSTRAINT.fold(domain, tuple(reversed(states))) == result


@pytest.mark.parametrize(
    ("values", "minimum", "expected"),
    [
        ([2, 2, -2], 2, "holds"),
        ([2, 0, -2], 2, "inconclusive"),
        ([2, -2, -2], 2, "violated"),
        ([2, 2, 0], 2, "holds"),
        ([0, -2, -2], 2, "violated"),
    ],
)
def test_complete_population_counts_certain_passes_and_possible_passes(
    values: list[int], minimum: int, expected: str
) -> None:
    domain = NumericDomain(
        unit="u",
        min_pass=minimum,
        members=tuple(
            NumericMember(
                member_id=str(index),
                left=NumericTerm(
                    operation="value",
                    operands=(
                        NumericInputs(subject=NumericSelector(metric="m", at={"row": str(index)})),
                    ),
                ),
            )
            for index in range(len(values))
        ),
        predicate=NumericBound(comparator="gt", threshold=0),
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    observations = [
        NUMERIC_CONSTRAINT.observe(
            binding,
            Case[NumericCase](
                case_id=str(index),
                value=NumericCase(
                    member_id=str(index),
                    left=(
                        NumericInputsCase(
                            subject=Measurement(
                                metric="m",
                                at={"row": str(index)},
                                value=value,
                                precision=1,
                                source=SourceRef(kind="text", path="r.md", raw=str(value)),
                            )
                        ),
                    ),
                ),
            ),
        )
        for index, value in enumerate(values)
    ]
    assert NUMERIC_CONSTRAINT.fold(domain, observations).outcome.tag == expected
    assert NUMERIC_CONSTRAINT.fold(domain, (*observations, *observations)).outcome.tag == expected
