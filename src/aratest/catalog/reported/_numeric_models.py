"""The finite numeric declaration grammar and source-carrying observations."""

from __future__ import annotations

import json
from collections.abc import Sequence
from fractions import Fraction
from typing import Annotated, ClassVar, Literal, Self

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from aratest.claims import Case, Measurement, SchemaRef
from aratest.claims._text import NonEmptyText

NumericOperation = Literal["value", "difference", "distance", "ratio"]
NumericReduction = Literal["single", "mean", "min", "max"]
NumericComparator = Literal["gt", "ge", "lt", "le"]
NumericOutcome = Literal["pass", "fail", "inconclusive"]


class NumericSelector(BaseModel, frozen=True, extra="forbid"):
    """Select exactly one reported cell by metric and coordinate subset."""

    metric: NonEmptyText
    at: dict[NonEmptyText, NonEmptyText]


class NumericInputs(BaseModel, frozen=True, extra="forbid"):
    """One primitive's source selectors, in their authored roles."""

    subject: NumericSelector
    reference: NumericSelector | None = None


def selector_key(selector: NumericSelector) -> str:
    return json.dumps([selector.metric, sorted(selector.at.items())], ensure_ascii=False)


def cell_key(cell: Measurement) -> str:
    """Cell identity includes coordinates: a table line can contain many cells."""
    return json.dumps(
        [cell.metric, sorted(cell.at.items()), cell.source.model_dump(mode="json")],
        ensure_ascii=False,
        sort_keys=True,
    )


def input_key(operation: NumericOperation, subject: str, reference: str | None) -> str:
    sides = [subject] if reference is None else [subject, reference]
    if operation == "distance":
        sides.sort()
    return json.dumps(sides, ensure_ascii=False)


def term_key(
    operation: NumericOperation, reduction: NumericReduction, inputs: Sequence[str]
) -> str:
    canonical_reduction = "single" if len(inputs) == 1 else reduction
    ordered = list(inputs) if canonical_reduction == "single" else sorted(inputs)
    return json.dumps([operation, canonical_reduction, ordered], ensure_ascii=False)


class NumericTerm(BaseModel, frozen=True, extra="forbid"):
    """One primitive applied to a finite population, followed by at most one reduction."""

    operation: NumericOperation
    operands: Annotated[tuple[NumericInputs, ...], Field(min_length=1)]
    reduction: NumericReduction = "single"

    @model_validator(mode="after")
    def _valid_population(self) -> Self:
        if self.reduction == "single" and len(self.operands) != 1:
            raise ValueError("single requires exactly one input group")
        keys: set[str] = set()
        for operand in self.operands:
            reference = operand.reference
            if self.operation == "value":
                if reference is not None:
                    raise ValueError("value forbids a reference")
            elif reference is None:
                raise ValueError(f"{self.operation} requires a reference")
            elif reference.metric != operand.subject.metric:
                raise ValueError("paired inputs must have the same metric")
            elif selector_key(reference) == selector_key(operand.subject):
                raise ValueError("subject and reference selectors must differ")
            key = input_key(
                self.operation,
                selector_key(operand.subject),
                None if reference is None else selector_key(reference),
            )
            if key in keys:
                raise ValueError("a reduction cannot repeat an input group")
            keys.add(key)
        return self

    def canonical_key(self) -> str:
        return term_key(
            self.operation,
            self.reduction,
            [
                input_key(
                    self.operation,
                    selector_key(operand.subject),
                    None if operand.reference is None else selector_key(operand.reference),
                )
                for operand in self.operands
            ],
        )


class NumericMember(BaseModel, frozen=True, extra="forbid"):
    """An identified evidence obligation, contributing at most one vote."""

    member_id: NonEmptyText
    left: NumericTerm
    right: NumericTerm | None = None


class NumericBound(BaseModel, frozen=True, extra="forbid"):
    """Compare the derived interval to a literal in its source scale."""

    mode: Literal["bound"] = "bound"
    comparator: NumericComparator
    threshold: FiniteFloat


class NumericRounded(BaseModel, frozen=True, extra="forbid"):
    """Require a value that prints as `target` at `quantum` under every tie rule.

    `target` must be a whole multiple of `quantum`: an off-grid target is not a printed value.
    """

    mode: Literal["rounded"] = "rounded"
    target: FiniteFloat
    quantum: Annotated[FiniteFloat, Field(gt=0)]

    @model_validator(mode="after")
    def _target_on_grid(self) -> Self:
        if (Fraction(str(self.target)) / Fraction(str(self.quantum))).denominator != 1:
            raise ValueError("target must be a whole multiple of quantum")
        return self


class NumericComparison(BaseModel, frozen=True, extra="forbid"):
    """Compare the two derived terms of every member."""

    mode: Literal["compare"] = "compare"
    comparator: NumericComparator


class NumericDomain(BaseModel, frozen=True, extra="forbid"):
    """A fixed complete member population and its minimum passing count."""

    unit: NonEmptyText
    members: Annotated[tuple[NumericMember, ...], Field(min_length=1)]
    predicate: Annotated[
        NumericBound | NumericRounded | NumericComparison, Field(discriminator="mode")
    ]
    min_pass: Annotated[int, Field(ge=1, strict=True)] | None = None

    @model_validator(mode="after")
    def _valid_members(self) -> Self:
        if self.min_pass is not None and self.min_pass > len(self.members):
            raise ValueError("min_pass exceeds the declared population")
        identifiers: set[str] = set()
        expressions: set[tuple[str, str | None]] = set()
        for member in self.members:
            if member.member_id in identifiers:
                raise ValueError("member IDs must be unique")
            identifiers.add(member.member_id)
            if isinstance(self.predicate, NumericComparison) != (member.right is not None):
                raise ValueError("only a term comparison requires a right term")
            key = (
                member.left.canonical_key(),
                None if member.right is None else member.right.canonical_key(),
            )
            if key in expressions:
                raise ValueError("member expressions must be unique")
            expressions.add(key)
        return self


class NumericInputsCase(BaseModel, frozen=True, extra="forbid"):
    """The original measurements of one primitive, including source and uncertainty."""

    subject: Measurement
    reference: Measurement | None = None


class NumericCase(BaseModel, frozen=True, extra="forbid"):
    """Every contributing leaf for one member; operations remain in the bound domain."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="aratest.numeric-case", version="1")

    member_id: NonEmptyText
    left: Annotated[tuple[NumericInputsCase, ...], Field(min_length=1)]
    right: Annotated[tuple[NumericInputsCase, ...], Field(min_length=1)] | None = None


class NumericProblem(BaseModel, frozen=True, extra="forbid"):
    """An unresolved leaf or an aliased evidence obligation."""

    reason: Literal["no_measurement", "ambiguous", "duplicate"]
    member_id: NonEmptyText
    role: NonEmptyText
    detail: NonEmptyText


class NumericResolution(BaseModel, frozen=True, extra="forbid"):
    """Fully resolved members, original population size, and every operand problem."""

    cases: tuple[Case[NumericCase], ...]
    expected: Annotated[int, Field(ge=0, strict=True)]
    problems: tuple[NumericProblem, ...]


class NumericMark(BaseModel, frozen=True, extra="forbid"):
    """A hashable observation with the actual checked case identity and arithmetic trace."""

    member_id: NonEmptyText
    case_id: NonEmptyText
    expression: tuple[str, str | None]
    outcome: NumericOutcome
    detail: str


class NumericState(BaseModel, frozen=True, extra="forbid"):
    """Set union is the associative, commutative and idempotent state combination."""

    marks: frozenset[NumericMark] = frozenset()
