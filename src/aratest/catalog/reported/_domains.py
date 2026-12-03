"""The domains of the four reported relations: what a declaration's operands may say.

Operands address measurements by metric and canonical coordinates in the
artifact's `MeasurementSet`, never by table. `where` holds pins both sides
share; each side adds its own pins. A domain is validated as a whole, and
every structural problem is reported together in one error.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Annotated, Final, Literal, get_args

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from aratest.claims._text import NonEmptyText

OrdinaryComparator = Literal["gt", "ge", "lt", "le"]
"""A comparator that compares the subject with the reference itself."""

RatioComparator = Literal["ratio_ge", "ratio_le"]
"""A comparator that compares the subject with `ratio` times the reference."""

Comparator = Literal["gt", "ge", "lt", "le", "ratio_ge", "ratio_le"]
"""Every comparator a reported relation accepts."""

RATIO_COMPARATORS: Final[frozenset[str]] = frozenset(get_args(RatioComparator))

type Coordinates = dict[NonEmptyText, NonEmptyText]
"""Canonical axis names mapped to canonical values."""

type Values = tuple[NonEmptyText, ...]
"""Declared values of one axis, in declared order."""


def _duplicates(values: Sequence[str]) -> list[str]:
    return sorted(value for value, count in Counter(values).items() if count > 1)


def _values_problems(name: str, values: Sequence[str], *, required: bool) -> list[str]:
    problems: list[str] = []
    if required and not values:
        problems.append(f"{name} must not be empty")
    duplicated = _duplicates(values)
    if duplicated:
        problems.append(f"{name} has duplicate values {duplicated}")
    return problems


def _ratio_problems(comparator: Comparator, ratio: float | None) -> list[str]:
    if comparator in RATIO_COMPARATORS:
        if ratio is None:
            return [f"the {comparator!r} comparator requires a ratio"]
        if not (math.isfinite(ratio) and ratio > 0):
            return [f"ratio must be finite and strictly positive, not {ratio!r}"]
        return []
    if ratio is not None:
        return [f"a ratio is admissible only with ratio_ge or ratio_le, not {comparator!r}"]
    return []


def _min_pass_problems(name: str, min_pass: int | None, scope: Sequence[str]) -> list[str]:
    if min_pass is not None and not 1 <= min_pass <= len(scope):
        return [f"{name} {min_pass} is out of range for {len(scope)} in-scope values"]
    return []


def _pin_problems(
    where: Mapping[str, str],
    sides: Mapping[str, Mapping[str, str]],
    iterated: Mapping[str, str],
) -> list[str]:
    """Conflicting pins between `where` and a side, and pins on an iterated axis."""

    problems: list[str] = []
    for side, pins in sides.items():
        conflicts = sorted(
            axis for axis, value in pins.items() if axis in where and where[axis] != value
        )
        if conflicts:
            problems.append(f"{side} and where pin different values on axes {conflicts}")
    for role, axis in iterated.items():
        pinned_by = sorted(name for name, pins in {"where": where, **sides}.items() if axis in pins)
        if pinned_by:
            problems.append(f"{', '.join(pinned_by)} pin the {role} axis {axis!r}")
    return problems


def _distinct_axes_problems(axes: Mapping[str, str | None]) -> list[str]:
    present = {role: axis for role, axis in axes.items() if axis is not None}
    if len(set(present.values())) != len(present):
        roles = ", ".join(f"{role} {axis!r}" for role, axis in present.items())
        return [f"{roles} must be distinct axes"]
    return []


def _distinct_sides_problems(
    names: tuple[str, str], where: Mapping[str, str], first: Coordinates, second: Coordinates
) -> list[str]:
    if {**where, **first} == {**where, **second}:
        return [
            f"{names[0]} and {names[1]} select the same coordinates; "
            "every pair would compare a measurement with itself"
        ]
    return []


def _raise(problems: list[str]) -> None:
    if problems:
        raise ValueError("; ".join(problems))


class _Domain(BaseModel, frozen=True, extra="forbid"):
    """Fields every reported domain shares."""

    metric: NonEmptyText
    over: NonEmptyText
    in_scope: Values
    where: Coordinates = Field(default_factory=dict)


class ConsistencyDomain(_Domain, frozen=True, extra="forbid"):
    """`treatment <comparator> baseline` at every `in_scope` value of `over`.

    `min_pass = k` asks for at least `k` passing values; `None` asks for all.
    """

    treatment: Coordinates
    baseline: Coordinates
    comparator: Comparator
    ratio: FiniteFloat | None = None
    min_pass: int | None = None

    @model_validator(mode="after")
    def _valid(self) -> ConsistencyDomain:
        _raise(
            [
                *_ratio_problems(self.comparator, self.ratio),
                *_values_problems("in_scope", self.in_scope, required=True),
                *_min_pass_problems("min_pass", self.min_pass, self.in_scope),
                *_pin_problems(
                    self.where,
                    {"treatment": self.treatment, "baseline": self.baseline},
                    {"over": self.over},
                ),
                *_distinct_sides_problems(
                    ("treatment", "baseline"), self.where, self.treatment, self.baseline
                ),
            ]
        )
        return self


class ComparativeDomain(_Domain, frozen=True, extra="forbid"):
    """`subject <comparator> reference` in scope, and checked where the claim widens.

    Every `in_scope` value must satisfy the relation. A `widen` value lies
    outside the declared scope; a hard failure there is classified against
    the claim's own text.
    """

    subject: Coordinates
    reference: Coordinates
    comparator: Comparator
    ratio: FiniteFloat | None = None
    widen: Values = ()

    @model_validator(mode="after")
    def _valid(self) -> ComparativeDomain:
        overlap = sorted(set(self.in_scope) & set(self.widen))
        _raise(
            [
                *_ratio_problems(self.comparator, self.ratio),
                *_values_problems("in_scope", self.in_scope, required=True),
                *_values_problems("widen", self.widen, required=False),
                *([f"values {overlap} are both in_scope and widen"] if overlap else []),
                *_pin_problems(
                    self.where,
                    {"subject": self.subject, "reference": self.reference},
                    {"over": self.over},
                ),
                *_distinct_sides_problems(
                    ("subject", "reference"), self.where, self.subject, self.reference
                ),
            ]
        )
        return self


class CompoundConsistencyDomain(_Domain, frozen=True, extra="forbid"):
    """Per group, a `consistency` scan over `in_scope` and a one-sided check at `id_value`.

    The ID check passes unless the treatment moves in the degrading direction
    by more than `id_tolerance`. It is decided only if the printed digits settle it.
    """

    treatment: Coordinates
    baseline: Coordinates
    group: NonEmptyText
    groups: Values
    comparator: OrdinaryComparator
    min_pass: int | None = None
    id_value: NonEmptyText
    id_comparator: OrdinaryComparator
    id_tolerance: Annotated[FiniteFloat, Field(ge=0)]

    @model_validator(mode="after")
    def _valid(self) -> CompoundConsistencyDomain:
        _raise(
            [
                *_values_problems("in_scope", self.in_scope, required=True),
                *_values_problems("groups", self.groups, required=True),
                *_min_pass_problems("min_pass", self.min_pass, self.in_scope),
                *(
                    [f"id_value {self.id_value!r} is also an in_scope value"]
                    if self.id_value in self.in_scope
                    else []
                ),
                *_distinct_axes_problems({"over": self.over, "group": self.group}),
                *_pin_problems(
                    self.where,
                    {"treatment": self.treatment, "baseline": self.baseline},
                    {"over": self.over, "group": self.group},
                ),
                *_distinct_sides_problems(
                    ("treatment", "baseline"), self.where, self.treatment, self.baseline
                ),
            ]
        )
        return self


class GroupOverride(BaseModel, frozen=True, extra="forbid"):
    """A group's own scope clause; it replaces both `in_scope` and `min_pass`."""

    in_scope: Values
    min_pass: int | None = None


class BestBaselineConsistencyDomain(_Domain, frozen=True, extra="forbid"):
    """The treatment beats every other value of `baseline_axis` at every in-scope cell.

    `treatment` pins the treatment's own value on `baseline_axis`. The
    cohort is read from the measurements: every other value of that axis
    with the domain's metric and pins, minus `exclude`. Without `group` there
    is one implicit group.
    """

    treatment: Coordinates
    baseline_axis: NonEmptyText
    exclude: Values = ()
    group: NonEmptyText | None = None
    groups: Values = ()
    comparator: Comparator
    ratio: FiniteFloat | None = None
    min_pass: int | None = None
    group_overrides: dict[NonEmptyText, GroupOverride] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _valid(self) -> BestBaselineConsistencyDomain:
        problems = [
            *_ratio_problems(self.comparator, self.ratio),
            *_values_problems("in_scope", self.in_scope, required=True),
            *_values_problems("exclude", self.exclude, required=False),
            *_min_pass_problems("min_pass", self.min_pass, self.in_scope),
            *_distinct_axes_problems(
                {"over": self.over, "group": self.group, "baseline_axis": self.baseline_axis}
            ),
        ]
        if self.baseline_axis not in self.treatment:
            problems.append(f"treatment must pin baseline_axis {self.baseline_axis!r}")
        iterated = {"over": self.over}
        if self.group is not None:
            iterated["group"] = self.group
        problems += _pin_problems(self.where, {"treatment": self.treatment}, iterated)
        if self.baseline_axis in self.where:
            problems.append(f"where pins baseline_axis {self.baseline_axis!r}")
        if self.group is None:
            if self.groups:
                problems.append("groups are given without a group axis")
            if self.group_overrides:
                problems.append("group_overrides are given without a group axis")
        else:
            problems += _values_problems("groups", self.groups, required=True)
        unknown = sorted(set(self.group_overrides) - set(self.groups))
        if unknown:
            problems.append(f"group_overrides name groups {unknown} that groups does not list")
        for name, override in sorted(self.group_overrides.items()):
            label = f"group_overrides[{name!r}]"
            problems += _values_problems(f"{label}.in_scope", override.in_scope, required=True)
            problems += _min_pass_problems(
                f"{label}.min_pass", override.min_pass, override.in_scope
            )
            if set(override.in_scope) == set(self.in_scope) and override.min_pass == self.min_pass:
                problems.append(f"{label} repeats the default clause")
        _raise(problems)
        return self

    def group_keys(self) -> tuple[str | None, ...]:
        """The declared groups, or the one implicit group `None`."""

        return (None,) if self.group is None else self.groups

    def clause(self, group: str | None) -> tuple[Values, int | None]:
        """The effective `(in_scope, min_pass)` of `group`, after its override."""

        override = None if group is None else self.group_overrides.get(group)
        if override is None:
            return self.in_scope, self.min_pass
        return override.in_scope, override.min_pass
