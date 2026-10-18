"""Exact count observations form an idempotent monoid without hiding conflicts."""

from __future__ import annotations

import json
from itertools import permutations

from hypothesis import given
from hypothesis import strategies as st

from aratest.catalog.reported import (
    REPORTED_COUNT,
    ReportedCountCase,
    ReportedCountDomain,
    ReportedCountMember,
    ReportedCountPredicate,
    ReportedCountSelector,
)
from aratest.claims import Binding, Case, ObservedCount, SourceRef, Violated


@given(st.lists(st.integers(min_value=0, max_value=25), min_size=3, max_size=3))
def test_count_observations_obey_monoid_laws_and_all_fact_conflicts_are_inconclusive(
    numerators: list[int],
) -> None:
    domain = ReportedCountDomain(
        members=(
            ReportedCountMember(
                member_id="m",
                selector=ReportedCountSelector(metric="successes", at={}),
                denominator=25,
            ),
        ),
        predicate=ReportedCountPredicate(comparator="eq", target=0),
    )
    counts = tuple(
        ObservedCount(
            metric="successes",
            at={},
            numerator=numerator,
            denominator=25,
            column=1,
            source=SourceRef(kind="table", path="results.md", line=5, raw=f"{numerator} / 25"),
        )
        for numerator in numerators
    )
    states = tuple(
        REPORTED_COUNT.observe(
            Binding[ReportedCountDomain, ReportedCountCase](
                claim_id="C", revision="r", domain=domain, counts=(count,)
            ),
            Case[ReportedCountCase](
                case_id=f"observed-{index}", value=ReportedCountCase(member_id="m", count=count)
            ),
        )
        for index, count in enumerate(counts)
    )
    left, middle, right = states
    empty = REPORTED_COUNT.empty(domain)
    assert REPORTED_COUNT.combine(left, empty) == left
    assert REPORTED_COUNT.combine(empty, left) == left
    assert REPORTED_COUNT.combine(left, left) == left
    assert REPORTED_COUNT.combine(left, middle) == REPORTED_COUNT.combine(middle, left)
    combined = REPORTED_COUNT.combine(REPORTED_COUNT.combine(left, middle), right)
    assert combined == REPORTED_COUNT.combine(left, REPORTED_COUNT.combine(middle, right))
    assert hash(combined) == hash(REPORTED_COUNT.combine(combined, combined))
    expected = (
        "inconclusive"
        if len(set(numerators)) != 1
        else "holds"
        if numerators[0] == 0
        else "violated"
    )
    decided = REPORTED_COUNT.decide(domain, combined)
    assert decided.outcome.tag == expected
    for order in permutations(states):
        assert REPORTED_COUNT.fold(domain, order) == decided
    assert REPORTED_COUNT.fold(domain, (*states, *states)) == decided
    if isinstance(decided.outcome, Violated):
        (witness,) = decided.outcome.witnesses
        assert witness.case_id == "observed-0"
        assert json.loads(witness.detail)["count"] == counts[0].model_dump(mode="json")


def test_changed_source_with_same_value_conflicts_before_other_member_failure() -> None:
    domain = ReportedCountDomain(
        members=tuple(
            ReportedCountMember(
                member_id=target,
                selector=ReportedCountSelector(metric="successes", at={"target": target}),
                denominator=25,
            )
            for target in ("A", "B")
        ),
        predicate=ReportedCountPredicate(comparator="eq", target=0),
    )
    states = []
    for index, (target, numerator, path) in enumerate(
        (("A", 0, "first.md"), ("A", 0, "second.md"), ("B", 1, "first.md"))
    ):
        count = ObservedCount(
            metric="successes",
            at={"target": target},
            numerator=numerator,
            denominator=25,
            column=1 if target == "A" else 2,
            source=SourceRef(kind="table", path=path, line=5, raw=f"{numerator} / 25"),
        )
        binding = Binding[ReportedCountDomain, ReportedCountCase](
            claim_id="C", revision="r", domain=domain, counts=(count,)
        )
        case = Case[ReportedCountCase](
            case_id=str(index), value=ReportedCountCase(member_id=target, count=count)
        )
        states.append(REPORTED_COUNT.observe(binding, case))
    assert REPORTED_COUNT.fold(domain, states).outcome.tag == "inconclusive"
    assert REPORTED_COUNT.fold(domain, tuple(reversed(states))) == REPORTED_COUNT.fold(
        domain, states
    )


def test_two_members_cannot_vote_with_different_aliases_of_one_physical_cell() -> None:
    domain = ReportedCountDomain(
        members=tuple(
            ReportedCountMember(
                member_id=target,
                selector=ReportedCountSelector(metric=f"successes-{target}", at={"target": target}),
                denominator=25,
            )
            for target in ("A", "B")
        ),
        predicate=ReportedCountPredicate(comparator="eq", target=0),
    )
    counts = tuple(
        ObservedCount(
            metric=f"successes-{target}",
            at={"target": target},
            numerator=0,
            denominator=25,
            column=1,
            source=SourceRef(kind="table", path="results.md", line=5, raw="0 / 25"),
        )
        for target in ("A", "B")
    )
    binding = Binding[ReportedCountDomain, ReportedCountCase](
        claim_id="C", revision="r", domain=domain, counts=counts
    )
    states = tuple(
        REPORTED_COUNT.observe(
            binding,
            Case[ReportedCountCase](
                case_id=target, value=ReportedCountCase(member_id=target, count=count)
            ),
        )
        for target, count in zip(("A", "B"), counts, strict=True)
    )
    assert REPORTED_COUNT.fold(domain, states).outcome.tag == "inconclusive"
