"""Explicit populations cannot gain weights or votes through aliases or missing leaves."""

from __future__ import annotations

from typing import Literal

import pytest
from pydantic import ValidationError

from aratest.catalog.reported import (
    NUMERIC_CONSTRAINT,
    NumericBound,
    NumericCase,
    NumericComparison,
    NumericDomain,
    NumericInputs,
    NumericInputsCase,
    NumericMember,
    NumericSelector,
    NumericTerm,
)
from aratest.claims import Binding, Case, Inconclusive, Measurement, MeasurementSet, SourceRef


@pytest.mark.parametrize("reduction", ["single", "mean", "min", "max"])
def test_singleton_reductions_cannot_manufacture_member_votes(
    reduction: Literal["single", "mean", "min", "max"],
) -> None:
    inputs = (NumericInputs(subject=NumericSelector(metric="m", at={"row": "a"})),)
    with pytest.raises(ValidationError):
        NumericDomain(
            unit="u",
            min_pass=1,
            predicate=NumericBound(comparator="gt", threshold=0),
            members=(
                NumericMember(member_id="a", left=NumericTerm(operation="value", operands=inputs)),
                NumericMember(
                    member_id="b",
                    left=NumericTerm(operation="value", reduction=reduction, operands=inputs),
                ),
            ),
        )


@pytest.mark.parametrize("reduction", ["mean", "min", "max"])
def test_reordered_populations_and_reversed_distances_are_the_same_obligation(
    reduction: Literal["mean", "min", "max"],
) -> None:
    a, b, c = (NumericSelector(metric="m", at={"row": row}) for row in ("a", "b", "c"))
    left = NumericTerm(
        operation="distance",
        reduction=reduction,
        operands=(NumericInputs(subject=a, reference=b), NumericInputs(subject=a, reference=c)),
    )
    right = NumericTerm(
        operation="distance",
        reduction=reduction,
        operands=(NumericInputs(subject=c, reference=a), NumericInputs(subject=b, reference=a)),
    )
    with pytest.raises(ValidationError):
        NumericDomain(
            unit="u",
            members=(
                NumericMember(member_id="one", left=left),
                NumericMember(member_id="two", left=right),
            ),
            predicate=NumericBound(comparator="ge", threshold=0),
        )
    with pytest.raises(ValidationError):
        NumericTerm(
            operation="distance",
            reduction=reduction,
            operands=(NumericInputs(subject=a, reference=b), NumericInputs(subject=b, reference=a)),
        )


def test_resolved_selector_aliases_cannot_make_duplicate_weights_or_votes() -> None:
    cells = MeasurementSet(
        measurements=tuple(
            Measurement(
                metric="m",
                at={"row": row, "table": "t"},
                value=value,
                precision=0,
                source=SourceRef(kind="table", path="t.md", line=3, raw=str(value)),
            )
            for row, value in (("a", 2), ("b", 3))
        )
    )
    a = NumericSelector(metric="m", at={"row": "a"})
    alias = NumericSelector(metric="m", at={"row": "a", "table": "t"})
    b = NumericSelector(metric="m", at={"row": "b"})
    weighted = NumericDomain(
        unit="u",
        members=(
            NumericMember(
                member_id="weighted",
                left=NumericTerm(
                    operation="value",
                    reduction="mean",
                    operands=(NumericInputs(subject=a), NumericInputs(subject=alias)),
                ),
            ),
        ),
        predicate=NumericBound(comparator="gt", threshold=0),
    )
    weight_resolution = NUMERIC_CONSTRAINT.resolve(weighted, cells)
    assert not weight_resolution.cases
    assert [problem.reason for problem in weight_resolution.problems] == ["duplicate"]
    votes = NumericDomain(
        unit="u",
        min_pass=1,
        members=(
            NumericMember(
                member_id="first",
                left=NumericTerm(
                    operation="distance", operands=(NumericInputs(subject=a, reference=b),)
                ),
            ),
            NumericMember(
                member_id="alias",
                left=NumericTerm(
                    operation="distance",
                    reduction="max",
                    operands=(NumericInputs(subject=b, reference=alias),),
                ),
            ),
        ),
        predicate=NumericBound(comparator="gt", threshold=0),
    )
    vote_resolution = NUMERIC_CONSTRAINT.resolve(votes, cells)
    assert vote_resolution.expected == 2
    assert len(vote_resolution.cases) == 1
    assert [problem.reason for problem in vote_resolution.problems] == ["duplicate"]
    self_pair = NumericDomain(
        unit="u",
        members=(
            NumericMember(
                member_id="self",
                left=NumericTerm(
                    operation="difference", operands=(NumericInputs(subject=a, reference=alias),)
                ),
            ),
        ),
        predicate=NumericBound(comparator="ge", threshold=0),
    )
    assert [
        problem.reason for problem in NUMERIC_CONSTRAINT.resolve(self_pair, cells).problems
    ] == ["duplicate"]


def test_same_line_cells_remain_distinct_and_shared_references_are_allowed() -> None:
    cells = MeasurementSet(
        measurements=tuple(
            Measurement(
                metric="m",
                at={"column": column},
                value=2,
                precision=0,
                source=SourceRef(kind="table", path="t.md", line=3, raw="2"),
            )
            for column in ("a", "b", "c")
        )
    )
    domain = NumericDomain(
        unit="u",
        members=tuple(
            NumericMember(
                member_id=column,
                left=NumericTerm(
                    operation="difference",
                    operands=(
                        NumericInputs(
                            subject=NumericSelector(metric="m", at={"column": column}),
                            reference=NumericSelector(metric="m", at={"column": "c"}),
                        ),
                    ),
                ),
            )
            for column in ("a", "b")
        ),
        predicate=NumericBound(comparator="ge", threshold=0),
    )
    resolution = NUMERIC_CONSTRAINT.resolve(domain, cells)
    assert resolution.expected == len(resolution.cases) == 2
    assert not resolution.problems
    assert (
        resolution.cases[0].value.left[0].reference == resolution.cases[1].value.left[0].reference
    )


def test_resolution_reports_every_missing_and_ambiguous_leaf_and_does_not_cache_across_calls() -> (
    None
):
    selectors = tuple(NumericSelector(metric="m", at={"row": row}) for row in ("a", "b", "c", "d"))
    domain = NumericDomain(
        unit="u",
        members=(
            NumericMember(
                member_id="m",
                left=NumericTerm(
                    operation="difference",
                    operands=(NumericInputs(subject=selectors[0], reference=selectors[1]),),
                ),
                right=NumericTerm(
                    operation="difference",
                    operands=(NumericInputs(subject=selectors[2], reference=selectors[3]),),
                ),
            ),
        ),
        predicate=NumericComparison(comparator="gt"),
    )
    ambiguous = MeasurementSet(
        measurements=tuple(
            Measurement(
                metric="m",
                at={"row": "a"},
                value=2,
                precision=0,
                source=SourceRef(kind="table", path=path, raw="2"),
            )
            for path in ("a.md", "b.md")
        )
    )
    resolution = NUMERIC_CONSTRAINT.resolve(domain, ambiguous)
    assert not resolution.cases
    assert resolution.expected == 1
    assert [problem.reason for problem in resolution.problems] == [
        "ambiguous",
        "no_measurement",
        "no_measurement",
        "no_measurement",
    ]
    assert {problem.role for problem in resolution.problems} == {
        "left[0].subject",
        "left[0].reference",
        "right[0].subject",
        "right[0].reference",
    }
    complete = MeasurementSet(
        measurements=tuple(
            Measurement(
                metric="m",
                at=selector.at,
                value=index,
                precision=0,
                source=SourceRef(kind="table", path="all.md", line=index + 1, raw=str(index)),
            )
            for index, selector in enumerate(selectors)
        )
    )
    assert not NUMERIC_CONSTRAINT.resolve(domain, complete).problems
    assert not NUMERIC_CONSTRAINT.resolve(domain, MeasurementSet()).cases


@pytest.mark.parametrize(
    "invalid",
    [
        "member",
        "extra",
        "missing",
        "metric",
        "coordinate",
        "roles",
        "reference",
        "right",
        "missing_right",
    ],
)
def test_observation_refuses_cases_outside_member_arity_coordinates_and_roles(invalid: str) -> None:
    inputs = tuple(
        NumericInputs(
            subject=NumericSelector(metric="m", at={"row": str(index), "role": "s"}),
            reference=NumericSelector(metric="m", at={"row": str(index), "role": "r"}),
        )
        for index in range(2)
    )
    compared = invalid == "missing_right"
    domain = NumericDomain(
        unit="u",
        members=(
            NumericMember(
                member_id="m",
                left=NumericTerm(operation="difference", reduction="mean", operands=inputs),
                right=NumericTerm(
                    operation="value",
                    operands=(NumericInputs(subject=NumericSelector(metric="m", at={"row": "x"})),),
                )
                if compared
                else None,
            ),
        ),
        predicate=NumericComparison(comparator="gt")
        if compared
        else NumericBound(comparator="ge", threshold=0),
    )
    groups = tuple(
        NumericInputsCase(
            subject=Measurement(
                metric="m",
                at=operand.subject.at,
                value=2,
                precision=0,
                source=SourceRef(kind="text", path="r.md", raw="2"),
            ),
            reference=Measurement(
                metric="m",
                at={"row": str(index), "role": "r"},
                value=1,
                precision=0,
                source=SourceRef(kind="text", path="r.md", raw="1"),
            ),
        )
        for index, operand in enumerate(inputs)
    )
    member_id = "unknown" if invalid == "member" else "m"
    right = groups if invalid == "right" else None
    if invalid == "extra":
        groups = (*groups, groups[0])
    elif invalid == "missing":
        groups = groups[:1]
    elif invalid in {"metric", "coordinate"}:
        subject = groups[0].subject.model_copy(
            update={"metric": "other"}
            if invalid == "metric"
            else {"at": {"row": "absent", "role": "s"}}
        )
        groups = (NumericInputsCase(subject=subject, reference=groups[0].reference), groups[1])
    elif invalid == "roles":
        reference = groups[0].reference
        assert reference is not None
        groups = (NumericInputsCase(subject=reference, reference=groups[0].subject), groups[1])
    elif invalid == "reference":
        groups = (NumericInputsCase(subject=groups[0].subject), groups[1])
    case = Case[NumericCase](
        case_id="actual", value=NumericCase(member_id=member_id, left=groups, right=right)
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    with pytest.raises(ValueError):
        NUMERIC_CONSTRAINT.observe(binding, case)


@pytest.mark.parametrize(
    "invalid",
    [
        "empty",
        "single",
        "no_reference",
        "value_reference",
        "metric",
        "same",
        "minimum_zero",
        "minimum_large",
        "minimum_boolean",
        "comparison",
        "literal_right",
        "blank",
        "duplicate_id",
    ],
)
def test_invalid_grammar_cannot_change_the_declared_obligation(invalid: str) -> None:
    a = NumericSelector(metric="m", at={"row": "a"})
    b = NumericSelector(metric="m", at={"row": "b"})
    with pytest.raises(ValidationError):
        match invalid:
            case "empty":
                NumericTerm(operation="value", operands=())
            case "single":
                NumericTerm(
                    operation="value", operands=(NumericInputs(subject=a), NumericInputs(subject=b))
                )
            case "no_reference":
                NumericTerm(operation="ratio", operands=(NumericInputs(subject=a),))
            case "value_reference":
                NumericTerm(operation="value", operands=(NumericInputs(subject=a, reference=b),))
            case "metric":
                NumericTerm(
                    operation="ratio",
                    operands=(
                        NumericInputs(subject=a, reference=NumericSelector(metric="other", at={})),
                    ),
                )
            case "same":
                NumericTerm(
                    operation="difference", operands=(NumericInputs(subject=a, reference=a),)
                )
            case "blank":
                NumericSelector(metric="m", at={" ": "a"})
            case _:
                left = NumericTerm(operation="value", operands=(NumericInputs(subject=a),))
                right = NumericTerm(operation="value", operands=(NumericInputs(subject=b),))
                member = NumericMember(
                    member_id="m", left=left, right=right if invalid == "literal_right" else None
                )
                NumericDomain(
                    unit="u",
                    members=(member, NumericMember(member_id="m", left=right))
                    if invalid == "duplicate_id"
                    else (member,),
                    predicate=NumericComparison(comparator="gt")
                    if invalid == "comparison"
                    else NumericBound(comparator="ge", threshold=0),
                    min_pass=0
                    if invalid == "minimum_zero"
                    else 2
                    if invalid == "minimum_large"
                    else True
                    if invalid == "minimum_boolean"
                    else None,
                )


@pytest.mark.parametrize("reduction", ["mean", "min", "max"])
def test_resolved_reordered_aliases_cannot_supply_an_additional_vote(
    reduction: Literal["mean", "min", "max"],
) -> None:
    cells = MeasurementSet(
        measurements=tuple(
            Measurement(
                metric="m",
                at={"row": row, "table": "t"},
                value=value,
                precision=0,
                source=SourceRef(kind="table", path="t.md", line=3, raw=str(value)),
            )
            for row, value in (("a", 2), ("b", 3), ("c", 1))
        )
    )
    a, b, c = (NumericSelector(metric="m", at={"row": row}) for row in ("a", "b", "c"))
    aa, bb, cc = (
        NumericSelector(metric="m", at={"row": row, "table": "t"}) for row in ("a", "b", "c")
    )
    domain = NumericDomain(
        unit="u",
        members=(
            NumericMember(
                member_id="original",
                left=NumericTerm(
                    operation="distance",
                    reduction=reduction,
                    operands=(
                        NumericInputs(subject=a, reference=c),
                        NumericInputs(subject=b, reference=c),
                    ),
                ),
            ),
            NumericMember(
                member_id="aliased",
                left=NumericTerm(
                    operation="distance",
                    reduction=reduction,
                    operands=(
                        NumericInputs(subject=cc, reference=bb),
                        NumericInputs(subject=cc, reference=aa),
                    ),
                ),
            ),
        ),
        predicate=NumericBound(comparator="gt", threshold=0),
        min_pass=1,
    )
    resolution = NUMERIC_CONSTRAINT.resolve(domain, cells)
    assert resolution.expected == 2
    assert len(resolution.cases) == 1
    assert [problem.reason for problem in resolution.problems] == ["duplicate"]


def test_custom_observations_cannot_count_one_resolved_expression_twice() -> None:
    selectors = (
        NumericSelector(metric="score", at={"model": "A"}),
        NumericSelector(metric="score", at={"dataset": "X"}),
        NumericSelector(metric="score", at={"model": "C"}),
    )
    domain = NumericDomain(
        unit="score",
        min_pass=2,
        members=tuple(
            NumericMember(
                member_id=str(index),
                left=NumericTerm(
                    operation="value",
                    operands=(NumericInputs(subject=selector),),
                ),
            )
            for index, selector in enumerate(selectors)
        ),
        predicate=NumericBound(comparator="gt", threshold=0),
    )
    original = MeasurementSet(
        measurements=tuple(
            Measurement(
                metric="score",
                at=coordinates,
                value=value,
                precision=0,
                source=SourceRef(kind="table", path="original.md", line=index + 1, raw=str(value)),
            )
            for index, (coordinates, value) in enumerate(
                (
                    ({"model": "A", "dataset": "Y"}, 2),
                    ({"model": "B", "dataset": "X"}, 2),
                    ({"model": "C", "dataset": "Z"}, -2),
                )
            )
        )
    )
    resolution = NUMERIC_CONSTRAINT.resolve(domain, original)
    assert not resolution.problems
    binding = Binding[NumericDomain, NumericCase](
        claim_id="C",
        revision="r",
        domain=domain,
        measurements=original.measurements,
    )
    shared = Measurement(
        metric="score",
        at={"model": "A", "dataset": "X"},
        value=2,
        precision=0,
        source=SourceRef(kind="table", path="additional.md", line=1, raw="2"),
    )
    observations = tuple(
        NUMERIC_CONSTRAINT.observe(
            binding,
            Case[NumericCase](
                case_id=f"observed-{index}",
                value=NumericCase(
                    member_id=str(index),
                    left=(NumericInputsCase(subject=cell),),
                ),
            ),
        )
        for index, cell in enumerate((shared, shared, original.measurements[2]))
    )
    assert isinstance(NUMERIC_CONSTRAINT.fold(domain, observations).outcome, Inconclusive)
