"""Exact reporting intervals decide numeric obligations without float arithmetic."""

from __future__ import annotations

import json
from fractions import Fraction
from typing import Literal

import pytest
from pydantic import BaseModel, ValidationError

from aratest.catalog.reported import (
    NUMERIC_CONSTRAINT,
    NumericBound,
    NumericCase,
    NumericComparison,
    NumericDomain,
    NumericInputs,
    NumericInputsCase,
    NumericMember,
    NumericRounded,
    NumericSelector,
    NumericTerm,
)
from aratest.claims import Binding, Case, Measurement, SourceRef, Spread


@pytest.mark.parametrize(
    ("comparator", "value", "precision", "expected"),
    [
        ("gt", 1.0, 0.0, "violated"),
        ("ge", 1.0, 0.0, "holds"),
        ("lt", 1.0, 0.0, "violated"),
        ("le", 1.0, 0.0, "holds"),
        ("gt", 1.0, 0.1, "inconclusive"),
        ("ge", 0.9, 0.1, "violated"),
        ("lt", 0.9, 0.1, "holds"),
        ("le", 1.1, 0.1, "violated"),
    ],
)
def test_literal_bounds_use_closed_reporting_intervals(
    comparator: Literal["gt", "ge", "lt", "le"],
    value: float,
    precision: float,
    expected: str,
) -> None:
    domain = NumericDomain(
        unit="score",
        members=(
            NumericMember(
                member_id="m",
                left=NumericTerm(
                    operation="value",
                    operands=(NumericInputs(subject=NumericSelector(metric="score", at={})),),
                ),
            ),
        ),
        predicate=NumericBound(comparator=comparator, threshold=1),
    )
    measurement = Measurement(
        metric="score",
        at={},
        value=value,
        precision=precision,
        source=SourceRef(kind="text", path="evidence/result.md", line=1, raw=str(value)),
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    case = Case[NumericCase](
        case_id="actual",
        value=NumericCase(member_id="m", left=(NumericInputsCase(subject=measurement),)),
    )
    assert (
        NUMERIC_CONSTRAINT.fold(domain, [NUMERIC_CONSTRAINT.observe(binding, case)]).outcome.tag
        == expected
    )


@pytest.mark.parametrize(
    ("value", "precision", "approximate", "expected"),
    [
        (1.125, 0.0, False, "holds"),
        (1.125, 0.01, False, "inconclusive"),
        (1.14, 0.0, False, "violated"),
        (1.12, 0.01, False, "holds"),
        (1.12, 0.0, True, "inconclusive"),
        (1.13, 0.01, False, "inconclusive"),
    ],
)
def test_rounded_band_includes_ties_but_refuses_partial_overlap_and_approximation(
    value: float, precision: float, approximate: bool, expected: str
) -> None:
    domain = NumericDomain(
        unit="score",
        members=(
            NumericMember(
                member_id="m",
                left=NumericTerm(
                    operation="value",
                    operands=(NumericInputs(subject=NumericSelector(metric="score", at={})),),
                ),
            ),
        ),
        predicate=NumericRounded(target=1.12, quantum=0.01),
    )
    measurement = Measurement(
        metric="score",
        at={},
        value=value,
        precision=precision,
        approximate=approximate,
        spread=Spread(kind="stderr", value=100),
        source=SourceRef(kind="text", path="result.md", raw=str(value)),
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    case = Case[NumericCase](
        case_id="real",
        value=NumericCase(member_id="m", left=(NumericInputsCase(subject=measurement),)),
    )
    assert (
        NUMERIC_CONSTRAINT.fold(domain, [NUMERIC_CONSTRAINT.observe(binding, case)]).outcome.tag
        == expected
    )
    assert (
        NumericCase.model_validate_json(case.value.model_dump_json()).left[0].subject.spread
        == measurement.spread
    )


@pytest.mark.parametrize(
    ("operation", "subject", "reference", "precision", "threshold", "expected"),
    [
        ("difference", 0.3, 0.2, 0.0, 0.1, "holds"),
        ("distance", -2.0, 1.0, 0.0, 3.0, "holds"),
        ("distance", 1.0, 1.1, 1.0, 0.0, "holds"),
        ("ratio", -4.0, 2.0, 0.0, -2.0, "holds"),
        ("ratio", 1.0, 0.5, 1.0, 0.0, "inconclusive"),
        ("ratio", 1.0, -2.0, 0.0, 0.0, "inconclusive"),
        ("difference", 1e308, -1e308, 0.0, 1e308, "holds"),
        ("ratio", 1e308, 1e-308, 0.0, 1e308, "holds"),
    ],
)
def test_primitives_use_exact_signed_arithmetic_and_refuse_nonpositive_denominators(
    operation: Literal["difference", "distance", "ratio"],
    subject: float,
    reference: float,
    precision: float,
    threshold: float,
    expected: str,
) -> None:
    inputs = NumericInputs(
        subject=NumericSelector(metric="m", at={"role": "s"}),
        reference=NumericSelector(metric="m", at={"role": "r"}),
    )
    domain = NumericDomain(
        unit="u",
        members=(
            NumericMember(member_id="m", left=NumericTerm(operation=operation, operands=(inputs,))),
        ),
        predicate=NumericBound(comparator="ge", threshold=threshold),
    )
    cells = tuple(
        Measurement(
            metric="m",
            at={"role": role},
            value=value,
            precision=precision,
            source=SourceRef(kind="table", path="table.md", line=3, raw=str(value)),
        )
        for role, value in (("s", subject), ("r", reference))
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    case = Case[NumericCase](
        case_id="actual",
        value=NumericCase(
            member_id="m", left=(NumericInputsCase(subject=cells[0], reference=cells[1]),)
        ),
    )
    state = NUMERIC_CONSTRAINT.observe(binding, case)
    assert NUMERIC_CONSTRAINT.fold(domain, [state]).outcome.tag == expected
    for mark in state.marks:
        detail = json.loads(mark.detail)
        if detail["left"]["interval"] is not None:
            low, high = detail["left"]["interval"]
            assert Fraction(low) <= Fraction(high)


@pytest.mark.parametrize(("reduction", "threshold"), [("mean", -1.0), ("min", -8.0), ("max", 4.0)])
def test_reductions_include_the_entire_enumerated_population(
    reduction: Literal["mean", "min", "max"], threshold: float
) -> None:
    inputs = tuple(
        NumericInputs(subject=NumericSelector(metric="m", at={"row": str(i)})) for i in range(3)
    )
    domain = NumericDomain(
        unit="u",
        members=(
            NumericMember(
                member_id="m",
                left=NumericTerm(operation="value", reduction=reduction, operands=inputs),
            ),
        ),
        predicate=NumericRounded(target=threshold, quantum=0.01),
    )
    cells = tuple(
        NumericInputsCase(
            subject=Measurement(
                metric="m",
                at={"row": str(i)},
                value=value,
                precision=0,
                source=SourceRef(kind="table", path="table.md", line=i + 3, raw=str(value)),
            )
        )
        for i, value in enumerate((1, 4, -8))
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    case = Case[NumericCase](case_id="actual", value=NumericCase(member_id="m", left=cells))
    assert (
        NUMERIC_CONSTRAINT.fold(domain, [NUMERIC_CONSTRAINT.observe(binding, case)]).outcome.tag
        == "holds"
    )
    approximate = cells[2].subject.model_copy(update={"approximate": True})
    uncertain = case.model_copy(
        update={
            "value": NumericCase(
                member_id="m", left=(*cells[:2], NumericInputsCase(subject=approximate))
            )
        }
    )
    assert (
        NUMERIC_CONSTRAINT.fold(
            domain, [NUMERIC_CONSTRAINT.observe(binding, uncertain)]
        ).outcome.tag
        == "inconclusive"
    )


def test_strict_term_comparison_does_not_make_a_tied_maximum_unique() -> None:
    left = NumericTerm(
        operation="value",
        operands=(NumericInputs(subject=NumericSelector(metric="m", at={"row": "a"})),),
    )
    right = NumericTerm(
        operation="value",
        reduction="max",
        operands=tuple(
            NumericInputs(subject=NumericSelector(metric="m", at={"row": row}))
            for row in ("b", "c")
        ),
    )
    domain = NumericDomain(
        unit="u",
        members=(NumericMember(member_id="m", left=left, right=right),),
        predicate=NumericComparison(comparator="gt"),
    )
    cells = tuple(
        NumericInputsCase(
            subject=Measurement(
                metric="m",
                at={"row": row},
                value=value,
                precision=0,
                source=SourceRef(kind="table", path="t.md", raw=str(value)),
            )
        )
        for row, value in (("a", 3), ("b", 2), ("c", 3))
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    case = Case[NumericCase](
        case_id="actual", value=NumericCase(member_id="m", left=(cells[0],), right=cells[1:])
    )
    assert (
        NUMERIC_CONSTRAINT.fold(domain, [NUMERIC_CONSTRAINT.observe(binding, case)]).outcome.tag
        == "violated"
    )


_NONFINITE: tuple[float, ...] = (float("nan"), float("inf"), -float("inf"))
_MEASUREMENT: dict[str, object] = {
    "metric": "m",
    "at": {},
    "precision": 0,
    "source": {"kind": "text", "path": "r.md", "raw": "number"},
}


@pytest.mark.parametrize(
    ("model", "data"),
    [
        *((NumericBound, {"comparator": "ge", "threshold": number}) for number in _NONFINITE),
        *((NumericRounded, {"target": number, "quantum": 1}) for number in _NONFINITE),
        *((NumericRounded, {"target": 1, "quantum": number}) for number in _NONFINITE),
        *((Measurement, {**_MEASUREMENT, "value": number}) for number in _NONFINITE),
        (NumericRounded, {"target": 1, "quantum": 0.0}),
        (NumericRounded, {"target": 1, "quantum": -0.01}),
    ],
)
def test_nonfinite_literals_source_values_and_nonpositive_quanta_are_rejected(
    model: type[BaseModel], data: dict[str, object]
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(data)


@pytest.mark.parametrize(
    ("operation", "left", "right", "expected"),
    [
        ("difference", [(True, True)], [], "holds"),
        ("difference", [(True, False)], [], "inconclusive"),
        ("distance", [(False, True)], [], "inconclusive"),
        ("value", [(True, None), (False, None)], [], "inconclusive"),
        ("value", [(True, None)], [(False, None)], "inconclusive"),
        ("ratio", [(True, False)], [], "inconclusive"),
        ("ratio", [(True, True), (False, False)], [], "holds"),
    ],
    ids=[
        "same-scale",
        "mixed-difference",
        "mixed-distance",
        "mixed-mean",
        "mixed-terms",
        "mixed-ratio",
        "ratios-have-no-scale",
    ],
)
def test_a_percentage_is_not_combined_with_a_number_printed_without_the_sign(
    operation: Literal["value", "difference", "distance", "ratio"],
    left: list[tuple[bool, bool | None]],
    right: list[tuple[bool, bool | None]],
    expected: str,
) -> None:
    """Each flag says whether a number has the sign. All values are far below the bound of 100."""

    def measurement(at: str, value: float, percent: bool) -> Measurement:
        return Measurement(
            metric="score",
            at={"cell": at},
            value=value,
            precision=1.0,
            percent=percent,
            source=SourceRef(kind="table", path="evidence/tables/t.md", raw=f"{value:g}"),
        )

    def side(
        name: str, value: float, flags: list[tuple[bool, bool | None]]
    ) -> tuple[NumericInputsCase, ...]:
        return tuple(
            NumericInputsCase(
                subject=measurement(f"{name}{index}-subject", value, subject),
                reference=None
                if reference is None
                else measurement(f"{name}{index}-reference", 5.0, reference),
            )
            for index, (subject, reference) in enumerate(flags)
        )

    def term(inputs: tuple[NumericInputsCase, ...]) -> NumericTerm:
        return NumericTerm(
            operation=operation,
            operands=tuple(
                NumericInputs(
                    subject=NumericSelector(metric="score", at=dict(row.subject.at)),
                    reference=None
                    if row.reference is None
                    else NumericSelector(metric="score", at=dict(row.reference.at)),
                )
                for row in inputs
            ),
            reduction="single" if len(inputs) == 1 else "mean",
        )

    left_cells, right_cells = side("left", 10.0, left), side("right", 50.0, right)
    domain = NumericDomain(
        unit="score",
        members=(
            NumericMember(
                member_id="m", left=term(left_cells), right=term(right_cells) if right else None
            ),
        ),
        predicate=NumericComparison(comparator="lt")
        if right
        else NumericBound(comparator="lt", threshold=100),
    )
    binding = Binding[NumericDomain, NumericCase](claim_id="C", revision="r", domain=domain)
    case = Case[NumericCase](
        case_id="m",
        value=NumericCase(member_id="m", left=left_cells, right=right_cells or None),
    )
    assert (
        NUMERIC_CONSTRAINT.fold(domain, [NUMERIC_CONSTRAINT.observe(binding, case)]).outcome.tag
        == expected
    )
