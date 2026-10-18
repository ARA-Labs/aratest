"""Resolution: from a reported domain to the measurement pairs it compares.

Every pair-based reported relation implements `ReportedPairing.resolve`, which
both its `bind` and `ReportedEvidence.generate` call. Each declared position selects
exactly one subject and one reference measurement with
`MeasurementSet.select(metric, where | side | positions)`; a selection that
finds no measurement or several is an `OperandProblem`. Every problem is
collected, so one resolution names every missing or ambiguous operand.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Annotated, Literal, Protocol, cast, runtime_checkable

from pydantic import BaseModel, Field

from aratest.catalog.reported._cases import CellPair
from aratest.catalog.reported._domains import BestBaselineConsistencyDomain
from aratest.claims import (
    Artifact,
    Case,
    MeasuredArtifact,
    Measurement,
    MeasurementSet,
    MissingEvidence,
)

OperandProblemReason = Literal["no_measurement", "ambiguous"]
"""Why an operand did not resolve: no measurement matched it, or several did."""


class OperandProblem(BaseModel, frozen=True, extra="forbid"):
    """One operand selection that did not find exactly one measurement.

    `role` names the operand (`subject`, `reference`, `treatment`,
    `baseline`, or `cohort` for a best-baseline cohort with no baseline),
    `at` the coordinates it selected with, and `found` how many measurements
    matched.
    """

    reason: OperandProblemReason
    role: str
    metric: str
    at: dict[str, str]
    found: Annotated[int, Field(ge=0)]

    @property
    def detail(self) -> str:
        """The problem in one line, for coverage reasons and binding errors."""

        if self.role == "cohort":
            return (
                f"no baseline of metric {self.metric!r} at {self.at} "
                "besides the treatment and the excluded values"
            )
        what = "no measurement" if self.reason == "no_measurement" else f"{self.found} measurements"
        return f"{self.role} of metric {self.metric!r} at {self.at}: {what}"

    def sort_key(self) -> tuple[str, str, str, str]:
        """Problems sort by coordinates, then role, metric, and reason."""

        return (canonical_position(self.at), self.role, self.metric, self.reason)


class PairResolution(BaseModel, frozen=True, extra="forbid"):
    """The cases a reported domain resolves to, how many it declares, and what is missing.

    `expected` counts the declared positions. `cases` holds one case for each
    position whose operands both resolved, and `problems` every operand that
    did not, sorted. Resolution is complete exactly when there is no problem.
    """

    cases: tuple[Case[CellPair], ...]
    expected: Annotated[int, Field(ge=0)]
    problems: tuple[OperandProblem, ...]


@runtime_checkable
class ReportedPairing[D: BaseModel](Protocol):
    """A relation whose cases are pairs of reported measurements."""

    def resolve(self, domain: D, measurements: MeasurementSet) -> PairResolution:
        """Resolve every declared position of `domain` in `measurements`."""
        ...


def canonical_position(positions: Mapping[str, str]) -> str:
    """The canonical JSON of the sorted `[axis, value]` pairs of `positions`."""

    return json.dumps(
        [[axis, value] for axis, value in sorted(positions.items())],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def matches(measurement: Measurement, metric: str, at: Mapping[str, str]) -> bool:
    """True when `measurement` has `metric` and every coordinate of `at`."""

    return measurement.metric == metric and all(
        measurement.at.get(axis) == value for axis, value in at.items()
    )


class Slot(BaseModel, frozen=True, extra="forbid"):
    """One declared position: its case-ID coordinates and the two selections it makes."""

    positions: dict[str, str]
    subject_role: str
    subject_at: dict[str, str]
    reference_role: str
    reference_at: dict[str, str]


def _select(
    measurements: MeasurementSet, metric: str, role: str, at: dict[str, str]
) -> Measurement | OperandProblem:
    found = measurements.select(metric, at)
    if len(found) == 1:
        return found[0]
    reason: OperandProblemReason = "no_measurement" if not found else "ambiguous"
    return OperandProblem(reason=reason, role=role, metric=metric, at=at, found=len(found))


def resolve_slots(
    measurements: MeasurementSet,
    metric: str,
    slots: Sequence[Slot],
    extra_problems: Iterable[OperandProblem] = (),
) -> PairResolution:
    """One case per slot whose two selections each find exactly one measurement.

    The case ID is the canonical JSON of the slot's positions. Problems are
    deduplicated, so an operand several slots share is reported once.
    """

    cases: list[Case[CellPair]] = []
    problems: dict[tuple[str, str, str, str], OperandProblem] = {}
    for problem in extra_problems:
        problems[problem.sort_key()] = problem
    for slot in slots:
        subject = _select(measurements, metric, slot.subject_role, slot.subject_at)
        reference = _select(measurements, metric, slot.reference_role, slot.reference_at)
        for selected in (subject, reference):
            if isinstance(selected, OperandProblem):
                problems[selected.sort_key()] = selected
        if isinstance(subject, Measurement) and isinstance(reference, Measurement):
            cases.append(
                Case[CellPair](
                    case_id=canonical_position(slot.positions),
                    value=CellPair(subject=subject, reference=reference),
                )
            )
    return PairResolution(
        cases=tuple(cases),
        expected=len(slots),
        problems=tuple(problems[key] for key in sorted(problems)),
    )


def reported_measurements(kind: str, art: Artifact) -> MeasurementSet:
    """Every number `art` reports; raise `MissingEvidence` when it is not a `MeasuredArtifact`.

    `bind` accepts any `Artifact`, so a reported relation checks at run time
    that the artifact reports numbers, and `bind` refuses one that does not
    with reason `missing_evidence`.
    """

    if not callable(getattr(art, "measurements", None)):
        raise MissingEvidence(
            f"relation {kind!r} reads reported numbers, "
            f"but the artifact ({type(art).__qualname__}) reports none"
        )
    return cast(MeasuredArtifact, art).measurements()


def require_complete(resolution: PairResolution) -> None:
    """Raise `MissingEvidence` naming every problem when `resolution` is incomplete."""

    if resolution.problems:
        raise MissingEvidence("; ".join(problem.detail for problem in resolution.problems))


def resolved_measurements(
    measurements: MeasurementSet, cases: Iterable[Case[CellPair]]
) -> tuple[Measurement, ...]:
    """Every measurement the cases compare, once each, in the set's order."""

    used = [side for case in cases for side in (case.value.subject, case.value.reference)]
    return tuple(
        measurement
        for measurement in measurements.measurements
        if any(measurement == other for other in used)
    )


def cohort_pins(domain: BestBaselineConsistencyDomain) -> dict[str, str]:
    """The pins a best-baseline cohort member shares: `where` and the treatment's other pins."""

    pins = {**domain.where, **domain.treatment}
    del pins[domain.baseline_axis]
    return pins


def expected_cohort(
    domain: BestBaselineConsistencyDomain, measurements: Iterable[Measurement]
) -> tuple[str, ...]:
    """The sorted baselines: other `baseline_axis` values with the domain's metric and pins.

    The treatment's own value and `exclude` are removed. Measurements that
    lack the axis do not contribute.
    """

    pins = cohort_pins(domain)
    values = {
        measurement.at[domain.baseline_axis]
        for measurement in measurements
        if domain.baseline_axis in measurement.at and matches(measurement, domain.metric, pins)
    }
    values.discard(domain.treatment[domain.baseline_axis])
    values.difference_update(domain.exclude)
    return tuple(sorted(values))


class CaseOutsideDomain(ValueError):
    """A case's measurements do not sit at a position the domain declares.

    `observe` raises it rather than guess what an unpositioned pair means.
    """

    def __init__(self, kind: str, case_id: str, detail: str) -> None:
        super().__init__(f"{kind}: case {case_id!r} is outside the declared domain: {detail}")
        self.kind = kind
        self.case_id = case_id
        self.detail = detail


def require_at(
    kind: str,
    case_id: str,
    role: str,
    measurement: Measurement,
    metric: str,
    at: Mapping[str, str],
) -> None:
    """Raise `CaseOutsideDomain` unless `measurement` has `metric` and every coordinate of `at`."""

    if not matches(measurement, metric, at):
        raise CaseOutsideDomain(
            kind,
            case_id,
            f"the {role} is {measurement.metric!r} at {dict(measurement.at)}, "
            f"not {metric!r} at {dict(at)}",
        )


def position(kind: str, case_id: str, measurement: Measurement, axis: str) -> str:
    """The value of `axis` in `measurement`'s coordinates; raise `CaseOutsideDomain` without it."""

    value = measurement.at.get(axis)
    if value is None:
        raise CaseOutsideDomain(kind, case_id, f"the subject has no coordinate on axis {axis!r}")
    return value
