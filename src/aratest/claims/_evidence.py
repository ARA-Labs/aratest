"""The evidence schema: reported numbers as measurements, independent of layout.

A relation reads a reported number through the artifact's `MeasurementSet`,
never through a source table's layout, so a result stated in a figure, in
prose, or in a run is as checkable as one in a table.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, FiniteFloat, field_validator, model_validator

from aratest.claims._text import NonEmptyText

SourceKind = Literal["table", "figure", "text", "run"]
"""Where in the artifact a measurement was reported."""


class SourceQualification(BaseModel, frozen=True, extra="forbid"):
    """An exact source quotation that qualifies an observation in the same file."""

    kind: Literal["approximate"] = "approximate"
    line: Annotated[int, Field(ge=1, strict=True)]
    quote: NonEmptyText


def _no_qualifications(value: tuple[SourceQualification, ...]) -> bool:
    return not value


class SourceRef(BaseModel, frozen=True, extra="forbid"):
    """Points into the artifact at the reported text of one number.

    `path` is artifact-relative and `/`-separated; `line` is 1-based when
    known. `raw` is the reported text of the number, verbatim, for the
    researcher.
    """

    kind: SourceKind
    path: NonEmptyText
    line: Annotated[int, Field(ge=1)] | None = None
    raw: str
    qualifications: tuple[SourceQualification, ...] = Field(
        default=(), exclude_if=_no_qualifications
    )


SpreadKind = Literal["plus_minus", "std", "stderr"]
"""What a reported spread measures. `plus_minus` is a `±` the source does not explain."""


class Spread(BaseModel, frozen=True, extra="forbid"):
    """A spread the source reports alongside a number."""

    kind: SpreadKind
    value: Annotated[FiniteFloat, Field(ge=0)]


def _is_false(value: bool) -> bool:
    return not value


class Measurement(BaseModel, frozen=True, extra="forbid"):
    """One reported number: a metric at named coordinates.

    `at` maps named axes to canonical values. `precision` is the resolution as
    reported, from the decimals shown and approximate markers. `approximate`
    is true when the source marks the number as approximate (`≈`, `~`); a
    relation never asserts an approximate number. It is a flag, not an
    infinite `precision`, because infinity does not survive JSON. `percent` is
    true when the number is printed with a percent sign: `value` is the printed
    number, not divided by 100, so a relation never compares it with a number
    printed without the sign. `spread` is present only when the source reports one.

    `at` is a mapping, so a `Measurement` is not hashable.
    """

    metric: NonEmptyText
    at: Mapping[str, str]
    value: FiniteFloat
    precision: Annotated[FiniteFloat, Field(ge=0)]
    approximate: bool = False
    percent: Annotated[bool, Field(exclude_if=_is_false)] = False
    spread: Spread | None = None
    source: SourceRef

    @field_validator("at", mode="after")
    @classmethod
    def _nonblank_coordinates(cls, at: Mapping[str, str]) -> Mapping[str, str]:
        for axis, value in at.items():
            if axis.strip() == "":
                raise ValueError(f"coordinate axis {axis!r} is blank")
            if value.strip() == "":
                raise ValueError(f"coordinate value for axis {axis!r} is blank")
        return at

    @model_validator(mode="after")
    def _retain_source_uncertainty(self) -> Self:
        if self.source.qualifications and not self.approximate:
            raise ValueError("an approximate source qualification requires approximate=True")
        return self


class ObservedCount(BaseModel, frozen=True, extra="forbid"):
    """An exact reported count, kept separate from rounded scalar measurements."""

    metric: NonEmptyText
    at: Mapping[str, str]
    numerator: Annotated[int, Field(ge=0, strict=True)]
    denominator: Annotated[int, Field(gt=0, strict=True)]
    column: Annotated[int, Field(ge=0, strict=True)]
    source: SourceRef

    @model_validator(mode="after")
    def _exact_count(self) -> Self:
        if self.numerator > self.denominator:
            raise ValueError("the numerator cannot exceed the denominator")
        if self.source.line is None:
            raise ValueError("an exact count requires its original source line")
        if self.source.qualifications:
            raise ValueError("an approximate source cannot supply an exact count")
        for axis, value in self.at.items():
            if not axis.strip() or not value.strip():
                raise ValueError("count coordinates must be nonblank")
        return self


def _no_counts(value: tuple[ObservedCount, ...]) -> bool:
    return not value


class MeasurementSet(BaseModel, frozen=True, extra="forbid"):
    """Scalar measurements and exact counts an artifact reports, in stable order."""

    measurements: tuple[Measurement, ...] = ()
    counts: tuple[ObservedCount, ...] = Field(default=(), exclude_if=_no_counts)

    def select(self, metric: str, where: Mapping[str, str]) -> tuple[Measurement, ...]:
        """The measurements of `metric` whose coordinates contain every pair in `where`.

        Results keep set order. Two sources may report the same coordinates;
        both are returned, and the relation decides what to do.
        """

        return tuple(
            measurement
            for measurement in self.measurements
            if measurement.metric == metric
            and all(
                axis in measurement.at and measurement.at[axis] == value
                for axis, value in where.items()
            )
        )

    def select_counts(self, metric: str, where: Mapping[str, str]) -> tuple[ObservedCount, ...]:
        """Select exact counts by metric and a subset of their named coordinates."""

        return tuple(
            count
            for count in self.counts
            if count.metric == metric
            and all(count.at.get(axis) == value for axis, value in where.items())
        )
