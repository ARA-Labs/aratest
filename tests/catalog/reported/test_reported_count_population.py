"""Count population resolution and observations retain distinct, bound source facts."""

from __future__ import annotations

import json
from typing import Literal

import pytest

from aratest.catalog.reported import (
    REPORTED_COUNT,
    CaseOutsideDomain,
    ReportedCountCase,
    ReportedCountDomain,
    ReportedCountMember,
    ReportedCountPredicate,
    ReportedCountSelector,
)
from aratest.claims import Binding, Case, MeasurementSet, ObservedCount, SourceRef, Violated


@pytest.mark.parametrize(
    ("comparator", "target", "expected"),
    [
        ("eq", 0, "violated"),
        ("lt", 3, "holds"),
        ("lt", 2, "violated"),
        ("le", 2, "holds"),
        ("le", 1, "violated"),
        ("gt", -1, "holds"),
        ("gt", 0, "violated"),
        ("ge", 0, "holds"),
        ("ge", 1, "violated"),
    ],
)
def test_complete_population_compares_exact_numerators_with_real_failing_witnesses(
    comparator: Literal["eq", "lt", "le", "gt", "ge"],
    target: int,
    expected: str,
) -> None:
    domain = ReportedCountDomain(
        members=tuple(
            ReportedCountMember(
                member_id=f"opaque:{target_name}",
                selector=ReportedCountSelector(metric="successes", at={"target": target_name}),
                denominator=25,
            )
            for target_name in ("A", "B")
        ),
        predicate=ReportedCountPredicate(comparator=comparator, target=target),
    )
    counts = tuple(
        ObservedCount(
            metric="successes",
            at={"target": target_name},
            numerator=numerator,
            denominator=25,
            column=column,
            source=SourceRef(kind="table", path="results.md", line=5, raw=f"{numerator} / 25"),
        )
        for target_name, numerator, column in (("A", 0, 1), ("B", 2, 2))
    )
    resolution = REPORTED_COUNT.resolve(domain, MeasurementSet(counts=counts))
    assert resolution.expected == 2
    assert not resolution.problems
    assert tuple(case.value.count for case in resolution.cases) == counts
    binding = Binding[ReportedCountDomain, ReportedCountCase](
        claim_id="C",
        revision="r",
        domain=domain,
        counts=counts,
    )
    states = tuple(REPORTED_COUNT.observe(binding, case) for case in resolution.cases)
    decided = REPORTED_COUNT.fold(domain, states)
    assert decided.outcome.tag == expected
    assert REPORTED_COUNT.fold(domain, tuple(reversed(states))) == decided
    if isinstance(decided.outcome, Violated):
        for witness in decided.outcome.witnesses:
            case = next(case for case in resolution.cases if case.case_id == witness.case_id)
            detail = json.loads(witness.detail)
            assert detail["count"] == case.value.count.model_dump(mode="json")
            assert detail["predicate"] == domain.predicate.model_dump(mode="json")
            assert detail["required_denominator"] == case.value.count.denominator
            assert detail["passed"] is False


@pytest.mark.parametrize(
    ("problem", "reason"),
    [
        ("missing", "no_count"),
        ("ambiguous", "ambiguous"),
        ("denominator", "denominator_mismatch"),
        ("selector_alias", "duplicate"),
        ("physical_alias", "duplicate"),
        ("duplicate_record", "ambiguous"),
    ],
)
def test_unresolved_members_preserve_population_and_never_count_twice(
    problem: str, reason: str
) -> None:
    first = ObservedCount(
        metric="successes",
        at={"target": "A", "arm": "model"},
        numerator=0,
        denominator=25,
        column=1,
        source=SourceRef(kind="table", path="results.md", line=5, raw="0 / 25"),
    )
    second = ObservedCount(
        metric="successes",
        at={"target": "B", "arm": "model"},
        numerator=0,
        denominator=25,
        column=2,
        source=SourceRef(kind="table", path="results.md", line=5, raw="0 / 25"),
    )
    counts = (first, second)
    second_selector = ReportedCountSelector(metric="successes", at={"target": "B"})
    denominator = 25
    if problem == "missing":
        counts = (first,)
    elif problem == "ambiguous":
        second_selector = ReportedCountSelector(metric="successes", at={"arm": "model"})
    elif problem == "denominator":
        denominator = 20
    elif problem == "selector_alias":
        second_selector = ReportedCountSelector(
            metric="successes", at={"target": "A", "arm": "model"}
        )
    elif problem == "physical_alias":
        counts = (first, ObservedCount.model_validate({**second.model_dump(), "column": 1}))
    else:
        counts = (first, second, second)
    domain = ReportedCountDomain(
        members=(
            ReportedCountMember(
                member_id="first",
                selector=ReportedCountSelector(metric="successes", at={"target": "A"}),
                denominator=25,
            ),
            ReportedCountMember(
                member_id="second", selector=second_selector, denominator=denominator
            ),
        ),
        predicate=ReportedCountPredicate(comparator="eq", target=0),
    )
    resolution = REPORTED_COUNT.resolve(domain, MeasurementSet(counts=counts))
    assert resolution.expected == 2
    assert len(resolution.cases) == 1
    assert [problem.reason for problem in resolution.problems] == [reason]
    binding = Binding[ReportedCountDomain, ReportedCountCase](
        claim_id="C",
        revision="r",
        domain=domain,
        counts=counts,
    )
    states = tuple(REPORTED_COUNT.observe(binding, case) for case in resolution.cases)
    assert REPORTED_COUNT.fold(domain, states).outcome.tag == "inconclusive"


@pytest.mark.parametrize(
    "change",
    [
        "member",
        "other_member",
        "metric",
        "at",
        "extra_at",
        "path",
        "line",
        "column",
        "raw",
        "denominator",
        "numerator",
        "unbound",
    ],
)
def test_observation_refuses_changed_member_or_any_bound_source_fact(change: str) -> None:
    count = ObservedCount(
        metric="successes",
        at={"target": "A", "arm": "model"},
        numerator=0,
        denominator=25,
        column=1,
        source=SourceRef(kind="table", path="results.md", line=5, raw="0 / 25"),
    )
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
    binding = Binding[ReportedCountDomain, ReportedCountCase](
        claim_id="C",
        revision="r",
        domain=domain,
        counts=() if change == "unbound" else (count,),
    )
    member_id = "A"
    if change == "member":
        member_id = "unknown"
    elif change == "other_member":
        member_id = "B"
    elif change == "metric":
        count = ObservedCount.model_validate({**count.model_dump(), "metric": "wrong"})
    elif change in {"at", "extra_at"}:
        at = {**count.at, "target": "B"} if change == "at" else {**count.at, "extra": "changed"}
        count = ObservedCount.model_validate({**count.model_dump(), "at": at})
    elif change in {"path", "line", "raw"}:
        source = count.source.model_dump()
        source[change] = {"path": "elsewhere.md", "line": 6, "raw": "00 / 25"}[change]
        count = ObservedCount.model_validate({**count.model_dump(), "source": source})
    elif change in {"column", "denominator", "numerator"}:
        value = {"column": 2, "denominator": 26, "numerator": 1}[change]
        count = ObservedCount.model_validate({**count.model_dump(), change: value})
    case = Case[ReportedCountCase](
        case_id="actual-case", value=ReportedCountCase(member_id=member_id, count=count)
    )
    with pytest.raises(CaseOutsideDomain):
        REPORTED_COUNT.observe(binding, case)
