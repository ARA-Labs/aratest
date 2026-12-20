"""Exact rational reporting intervals and their reproducible arithmetic traces."""

from __future__ import annotations

from fractions import Fraction
from typing import assert_never

from pydantic import BaseModel

from aratest.catalog.reported._numeric_models import (
    NumericBound,
    NumericCase,
    NumericComparator,
    NumericComparison,
    NumericDomain,
    NumericInputsCase,
    NumericMember,
    NumericOperation,
    NumericOutcome,
    NumericRounded,
    NumericTerm,
)
from aratest.claims import Measurement

Interval = tuple[Fraction, Fraction]
EncodedInterval = tuple[str, str]


def _encode(interval: Interval | None) -> EncodedInterval | None:
    return None if interval is None else (str(interval[0]), str(interval[1]))


def _source_interval(cell: Measurement) -> Interval:
    value = Fraction(str(cell.value))
    half_quantum = Fraction(str(cell.precision)) / 2
    return value - half_quantum, value + half_quantum


def _difference(left: Interval, right: Interval) -> Interval:
    return left[0] - right[1], left[1] - right[0]


class PrimitiveTrace(BaseModel, frozen=True, extra="forbid"):
    inputs: NumericInputsCase
    subject_interval: EncodedInterval
    reference_interval: EncodedInterval | None
    interval: EncodedInterval | None
    difference_interval: EncodedInterval | None = None
    endpoint_quotients: tuple[str, ...] = ()
    refusal: str | None = None


class TermTrace(BaseModel, frozen=True, extra="forbid"):
    operation: str
    reduction: str
    primitives: tuple[PrimitiveTrace, ...]
    interval: EncodedInterval | None


class PredicateTrace(BaseModel, frozen=True, extra="forbid"):
    member_id: str
    unit: str
    left: TermTrace
    right: TermTrace | None
    predicate: NumericBound | NumericRounded | NumericComparison
    comparison_interval: EncodedInterval | None
    target_band: EncodedInterval | None
    outcome: NumericOutcome
    reason: str


def _primitive(
    operation: NumericOperation, inputs: NumericInputsCase
) -> tuple[Interval | None, PrimitiveTrace]:
    subject = _source_interval(inputs.subject)
    reference = None if inputs.reference is None else _source_interval(inputs.reference)
    refusal: str | None = None
    result: Interval | None = None
    difference: Interval | None = None
    quotients: tuple[Fraction, ...] = ()
    if inputs.subject.approximate or (
        inputs.reference is not None and inputs.reference.approximate
    ):
        refusal = "approximate contributor"
    elif operation == "value":
        result = subject
    else:
        if reference is None:
            raise ValueError(f"{operation} requires a reference")
        match operation:
            case "difference":
                difference = _difference(subject, reference)
                result = difference
            case "distance":
                difference = _difference(subject, reference)
                low, high = difference
                result = (
                    Fraction(0) if low <= 0 <= high else min(abs(low), abs(high)),
                    max(abs(low), abs(high)),
                )
            case "ratio":
                if reference[0] <= 0:
                    refusal = "reference interval is not strictly positive"
                else:
                    quotients = tuple(s / r for s in subject for r in reference)
                    result = min(quotients), max(quotients)
            case _:
                assert_never(operation)
    return result, PrimitiveTrace(
        inputs=inputs,
        subject_interval=(str(subject[0]), str(subject[1])),
        reference_interval=_encode(reference),
        interval=_encode(result),
        difference_interval=_encode(difference),
        endpoint_quotients=tuple(str(value) for value in quotients),
        refusal=refusal,
    )


def _scales(term: NumericTerm, inputs: tuple[NumericInputsCase, ...]) -> frozenset[bool]:
    """Whether the numbers behind a term have a percent sign; both answers mean mixed scales.

    A ratio has no scale of its own, so it only reports a pair that mixes them.
    """

    pairs = [
        frozenset(cell.percent for cell in (group.subject, group.reference) if cell is not None)
        for group in inputs
    ]
    if term.operation == "ratio":
        pairs = [pair for pair in pairs if len(pair) > 1]
    return frozenset[bool]().union(*pairs)


def _term(
    term: NumericTerm, inputs: tuple[NumericInputsCase, ...]
) -> tuple[Interval | None, TermTrace]:
    intervals: list[Interval] = []
    traces: list[PrimitiveTrace] = []
    for group in inputs:
        interval, trace = _primitive(term.operation, group)
        traces.append(trace)
        if interval is not None:
            intervals.append(interval)
    result: Interval | None = None
    if len(intervals) == len(inputs):
        match term.reduction:
            case "single":
                (result,) = intervals
            case "mean":
                result = (
                    sum((interval[0] for interval in intervals), Fraction(0)) / len(intervals),
                    sum((interval[1] for interval in intervals), Fraction(0)) / len(intervals),
                )
            case "min":
                result = (
                    min(interval[0] for interval in intervals),
                    min(interval[1] for interval in intervals),
                )
            case "max":
                result = (
                    max(interval[0] for interval in intervals),
                    max(interval[1] for interval in intervals),
                )
            case _:
                assert_never(term.reduction)
    return result, TermTrace(
        operation=term.operation,
        reduction=term.reduction,
        primitives=tuple(traces),
        interval=_encode(result),
    )


def _bound(
    interval: Interval, comparator: NumericComparator, threshold: Fraction
) -> NumericOutcome:
    low, high = interval
    match comparator:
        case "gt":
            passed, failed = low > threshold, high <= threshold
        case "ge":
            passed, failed = low >= threshold, high < threshold
        case "lt":
            passed, failed = high < threshold, low >= threshold
        case "le":
            passed, failed = high <= threshold, low > threshold
        case _:
            assert_never(comparator)
    return "pass" if passed else "fail" if failed else "inconclusive"


def _printed_target(
    term: NumericTerm,
    inputs: tuple[NumericInputsCase, ...],
    target: Fraction,
    quantum: Fraction,
) -> bool:
    """Whether the term is one unreduced cell printed as the target at the target's quantum.

    Such a reading is the target by identity, whatever tie rule printed it. Every other
    interval must lie in the open band, so that no endpoint depends on a tie rule.
    """

    if term.operation != "value" or len(inputs) != 1:
        return False
    cell = inputs[0].subject
    return (
        not cell.approximate
        and Fraction(str(cell.precision)) == quantum
        and Fraction(str(cell.value)) == target
    )


def evaluate(
    domain: NumericDomain, member: NumericMember, case: NumericCase
) -> tuple[NumericOutcome, str]:
    """Evaluate a validated member, retaining all leaves and all intermediate intervals."""
    left, left_trace = _term(member.left, case.left)
    right: Interval | None = None
    right_trace: TermTrace | None = None
    if member.right is not None:
        if case.right is None:
            raise ValueError("comparison requires right inputs")
        right, right_trace = _term(member.right, case.right)
    predicate = domain.predicate
    scales = _scales(member.left, case.left)
    if member.right is not None and case.right is not None:
        scales |= _scales(member.right, case.right)
    if len(scales) > 1:
        left = right = None
    comparison = left
    band: Interval | None = None
    outcome: NumericOutcome = "inconclusive"
    if isinstance(predicate, NumericComparison):
        comparison = None if left is None or right is None else _difference(left, right)
        if comparison is not None:
            outcome = _bound(comparison, predicate.comparator, Fraction(0))
    elif isinstance(predicate, NumericBound):
        if left is not None:
            outcome = _bound(left, predicate.comparator, Fraction(str(predicate.threshold)))
    else:
        target, quantum = Fraction(str(predicate.target)), Fraction(str(predicate.quantum))
        band = target - quantum / 2, target + quantum / 2
        if left is not None:
            if _printed_target(member.left, case.left, target, quantum) or (
                band[0] < left[0] and left[1] < band[1]
            ):
                outcome = "pass"
            elif left[1] < band[0] or left[0] > band[1]:
                outcome = "fail"
    reason = (
        "only some of the compared numbers have a percent sign"
        if len(scales) > 1
        else "a contributor refused interval evaluation"
        if comparison is None
        else "the full interval satisfies the predicate"
        if outcome == "pass"
        else "the full interval contradicts the predicate"
        if outcome == "fail"
        else "the interval overlaps the decision boundary"
    )
    trace = PredicateTrace(
        member_id=member.member_id,
        unit=domain.unit,
        left=left_trace,
        right=right_trace,
        predicate=predicate,
        comparison_interval=_encode(comparison),
        target_band=_encode(band),
        outcome=outcome,
        reason=reason,
    )
    return outcome, trace.model_dump_json()
