"""`monotonic`: the metric moves in one direction along a swept setting.

Every read run of a `RunBatch` case becomes a point: the numeric value of its
`axis` setting and its metric value. Points that share an axis value are
averaged exactly, so ties do not depend on order; the averages are sorted by
axis, and the largest step against `direction` (the backslide) is compared
with `tolerance`. Below it holds, equal is inconclusive, above is violated by
the cases of the two points around the worst backslide. Fewer than two
distinct axis values cannot show a direction and are inconclusive.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise
from typing import ClassVar, Final, Literal

from pydantic import BaseModel, model_validator

from aratest.catalog.cases import Run, RunBatch, Text
from aratest.catalog.generative._common import (
    EMPTY_GATE,
    ControlRequirement,
    GateState,
    Positive,
    checked_controls,
    exact,
    gate,
    judged_case,
    out_of_range,
    rejected_case,
    reported,
    show,
)
from aratest.claims import (
    Artifact,
    Binding,
    Case,
    Decided,
    Holds,
    Inconclusive,
    MonoidalRelation,
    Violated,
    Witness,
)

MonotoneDirection = Literal["non_decreasing", "non_increasing"]
"""The direction the metric moves as the axis value grows."""


class MonotonicDomain(BaseModel, frozen=True, extra="forbid"):
    """The metric, the swept setting, its direction, the tolerated backslide, and controls.

    `include_reference` also reads the reference runs, which then need the
    axis setting too.
    """

    metric: Text
    axis: Text
    direction: MonotoneDirection
    tolerance: Positive
    include_reference: bool = True
    controls: tuple[ControlRequirement, ...] = ()

    @model_validator(mode="after")
    def _controls(self) -> MonotonicDomain:
        checked_controls(self.controls, accepts_paired_shift=True)
        return self


type Point = tuple[Fraction, Fraction, str, str]
"""One read run: its axis value, its metric value, its case ID, and its run ID."""


@dataclass(frozen=True, slots=True)
class MonotonicState:
    """The gate state and every point read; `combine` unites both."""

    gate: GateState = EMPTY_GATE
    points: frozenset[Point] = frozenset()


def _axis_value(run: Run, axis: str) -> Fraction | None:
    value = run.setting.get(axis)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return Fraction(value)


@dataclass(frozen=True, slots=True)
class _Level:
    axis: Fraction
    mean: Fraction
    cases: frozenset[str]


def _levels(points: frozenset[Point]) -> list[_Level]:
    """The points grouped by axis value, each group's exact mean metric, sorted by axis."""

    grouped: dict[Fraction, list[Point]] = {}
    for point in points:
        grouped.setdefault(point[0], []).append(point)
    return [
        _Level(
            axis=axis,
            mean=sum((point[1] for point in group), Fraction(0)) / len(group),
            cases=frozenset(point[2] for point in group),
        )
        for axis, group in sorted(grouped.items())
    ]


class Monotonic(MonoidalRelation[MonotonicDomain, RunBatch, MonotonicState]):
    """The `monotonic` relation over `RunBatch` cases, in monoid form."""

    __slots__ = ()

    kind: ClassVar[str] = "monotonic"
    version: ClassVar[str] = "1"
    domain_model: type[MonotonicDomain] = MonotonicDomain
    case_model: type[RunBatch] = RunBatch

    def bind(
        self, claim_id: str, domain: MonotonicDomain, art: Artifact
    ) -> Binding[MonotonicDomain, RunBatch]:
        """Bind nothing from the artifact: the domain is the whole claim."""

        return Binding[MonotonicDomain, RunBatch](
            claim_id=claim_id, revision=art.revision, domain=domain
        )

    def observe(
        self, binding: Binding[MonotonicDomain, RunBatch], case: Case[RunBatch]
    ) -> MonotonicState:
        """Gate one case and read each run as a point; a run without a numeric axis rejects it."""

        domain = binding.domain
        batch = case.value
        read = (*batch.treatment, *(batch.reference if domain.include_reference else ()))
        axes = [_axis_value(run, domain.axis) for run in read]
        if batch.metric != domain.metric or any(axis is None for axis in axes):
            return MonotonicState(gate=rejected_case(case.case_id))
        case_gate = judged_case(
            case.case_id,
            domain.controls,
            batch.controls,
            reference=batch.reference,
            incomplete=any(run.value is None for run in read),
        )
        if not case_gate.clean:
            return MonotonicState(gate=case_gate)
        points: set[Point] = set()
        for run, axis in zip(read, axes, strict=True):
            assert axis is not None and run.value is not None
            points.add((axis, exact(run.value), case.case_id, run.run_id))
        return MonotonicState(gate=case_gate, points=frozenset(points))

    def empty(self, domain: MonotonicDomain) -> MonotonicState:
        """No observation."""

        return MonotonicState()

    def combine(self, left: MonotonicState, right: MonotonicState) -> MonotonicState:
        """Unite the gate states and the points."""

        return MonotonicState(gate=left.gate.combine(right.gate), points=left.points | right.points)

    def decide(self, domain: MonotonicDomain, state: MonotonicState) -> Decided:
        """Gate, then compare the worst backslide between adjacent axis levels with the tolerance."""

        gated = gate(state.gate)
        if gated is not None:
            return gated
        levels = _levels(state.points)
        if len(levels) < 2:
            return Decided(
                outcome=Inconclusive(),
                basis="too_few_levels",
                note=f"{len(levels)} distinct value(s) of {domain.axis!r} cannot show a direction",
            )
        worst = Fraction(0)
        at: list[tuple[_Level, _Level]] = []
        for before, after in pairwise(levels):
            step = after.mean - before.mean
            backslide = -step if domain.direction == "non_decreasing" else step
            if backslide > worst:
                worst, at = backslide, [(before, after)]
            elif backslide == worst and backslide > 0:
                at.append((before, after))
        statistic = reported(worst)
        if statistic is None:
            return out_of_range("the largest backslide", worst)
        tolerance = exact(domain.tolerance)
        note = (
            f"the largest backslide against {domain.direction} over {len(levels)} values of "
            f"{domain.axis!r} is {show(worst)}; tolerance {show(tolerance)}"
        )
        if worst < tolerance:
            return Decided(
                outcome=Holds(), basis="within_tolerance", note=note, statistic=statistic
            )
        if worst == tolerance:
            return Decided(
                outcome=Inconclusive(), basis="at_tolerance", note=note, statistic=statistic
            )
        details: dict[str, list[str]] = {}
        for before, after in at:
            detail = (
                f"{domain.axis}={show(before.axis)}: {show(before.mean)} -> "
                f"{domain.axis}={show(after.axis)}: {show(after.mean)}"
            )
            for case_id in before.cases | after.cases:
                details.setdefault(case_id, []).append(detail)
        return Decided(
            outcome=Violated(
                witnesses=tuple(
                    Witness(case_id=case_id, detail="; ".join(sorted(details[case_id])))
                    for case_id in sorted(details)
                )
            ),
            basis="beyond_tolerance",
            note=note,
            statistic=statistic,
        )


MONOTONIC: Final[Monotonic] = Monotonic()
"""The installed `monotonic` relation."""
