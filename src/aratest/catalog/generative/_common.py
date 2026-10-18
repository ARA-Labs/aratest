"""Domain parts and the control gate every generative relation shares.

A generative relation decides a claim from runs an experiment produced. Before
it computes any statistic it runs one gate over the merged state: a case with
another metric or with unusable samples was rejected, a reproduction control
that did not reproduce, a control that failed, and a run that produced no
value each make the relation `Inconclusive`, with a stable `basis` naming the
first cause. A required control a case does not carry fails, so the gate is
fail-closed. Controls a case carries but the domain does not name are left in
the case, unjudged.

Every number a relation compares is a `Fraction` built from the finite float
it was given, so means and sums are exact, and bands compare exactly. A
statistic is reported as `float(fraction)`; one too large for a float makes
the relation `Inconclusive` with basis `numerical_range` rather than report an
infinity.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Annotated, Final, Literal

from pydantic import BaseModel, Field, StrictInt, model_validator

from aratest.catalog.cases import (
    ControlRuns,
    FiniteNumber,
    Run,
    RunPair,
    SettingValue,
    Sha256,
    Text,
    scalar_key,
)
from aratest.claims import Decided, Holds, Inconclusive, Violated, Witness

type NonNegative = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0)]
"""A finite number at least zero."""

type Positive = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0)]
"""A finite number above zero."""

type Proportion = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0, le=1)]
"""A number in `[0, 1]`."""

ShiftDirection = Literal["increase", "decrease"]
"""Which way a value must move: up, or down."""

Quantifier = Literal["mean", "each"]
"""Whether a band bounds the exact mean of the runs, or every run's value."""

GateBasis = Literal[
    "no_cases", "rejected_cases", "baseline_not_reproduced", "controls_failed", "incomplete_runs"
]
"""The gate's `Decided.basis` values, in precedence order."""

NUMERICAL_RANGE: Final[str] = "numerical_range"
"""The basis of a statistic too large to report as a finite float."""


def exact(value: float) -> Fraction:
    """`value` as the exact rational number the float denotes."""

    return Fraction(value)


def reported(value: Fraction) -> float | None:
    """`value` as a float, or `None` when it is too large to be a finite float."""

    try:
        return float(value)
    except OverflowError:
        return None


def show(value: Fraction) -> str:
    """`value` for a note: the shortest float text, or the exact fraction when it overflows."""

    as_float = reported(value)
    return str(value) if as_float is None else repr(as_float)


class Band(BaseModel, frozen=True, extra="forbid"):
    """An inclusive interval with at least one finite bound; `None` leaves a side open."""

    lower: FiniteNumber | None = None
    upper: FiniteNumber | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Band:
        if self.lower is None and self.upper is None:
            raise ValueError("a band needs at least one bound")
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError(f"the band's lower bound {self.lower} exceeds its upper {self.upper}")
        return self

    def contains(self, value: Fraction) -> bool:
        """Whether `value` lies in the band, bounds included, compared exactly."""

        if self.lower is not None and value < exact(self.lower):
            return False
        return self.upper is None or value <= exact(self.upper)

    def describe(self) -> str:
        """The band as interval text."""

        lower = "-inf" if self.lower is None else repr(self.lower)
        upper = "inf" if self.upper is None else repr(self.upper)
        return f"[{lower}, {upper}]"


class PairedShift(BaseModel, frozen=True, extra="forbid"):
    """A control rerun beside the reference, which must move by at least `min_shift`.

    The control and the reference must hold the same `(unit, repetition)`
    keys, one run each. For every key, both values must lie in their bands
    when given, and the control's value minus the reference's (the reverse for
    `decrease`) must be at least `min_shift`. It needs a reference arm, so
    only relations over `RunBatch` accept it.
    """

    rule: Literal["paired_shift"] = "paired_shift"
    control_id: Text
    direction: ShiftDirection
    min_shift: NonNegative
    reference_within: Band | None = None
    control_within: Band | None = None


class ValueWithin(BaseModel, frozen=True, extra="forbid"):
    """Every run of the control produced a value in `band`."""

    rule: Literal["value_within"] = "value_within"
    control_id: Text
    band: Band


class PooledCountWithin(BaseModel, frozen=True, extra="forbid"):
    """The control's binary samples, pooled over its runs, total `trials` with a sum in `count`.

    Every control run must carry samples, and every sample must be 0 or 1.
    """

    rule: Literal["pooled_count_within"] = "pooled_count_within"
    control_id: Text
    count: Band
    trials: Annotated[StrictInt, Field(gt=0)]


class Reproduces(BaseModel, frozen=True, extra="forbid"):
    """The control has exactly one run, it succeeded, and it matches every given field.

    At least one expected field is given. Expected samples need their
    expected sample IDs, in the same order, so a match compares like with
    like. A control that does not reproduce makes the relation
    `Inconclusive` with basis `baseline_not_reproduced`.
    """

    rule: Literal["reproduces"] = "reproduces"
    control_id: Text
    expected_samples: tuple[FiniteNumber, ...] | None = None
    expected_sample_ids: tuple[Text, ...] | None = None
    expected_evidence_digest: Sha256 | None = None

    @model_validator(mode="after")
    def _something_to_match(self) -> Reproduces:
        given = (self.expected_samples, self.expected_sample_ids, self.expected_evidence_digest)
        if all(field is None for field in given):
            raise ValueError("a reproduction control must expect samples, sample IDs, or a digest")
        if self.expected_samples is not None:
            if self.expected_sample_ids is None:
                raise ValueError("expected samples need their expected sample IDs")
            if len(self.expected_sample_ids) != len(self.expected_samples):
                raise ValueError(
                    f"{len(self.expected_samples)} expected samples but "
                    f"{len(self.expected_sample_ids)} expected sample IDs"
                )
        return self


type ControlRequirement = Annotated[
    PairedShift | ValueWithin | PooledCountWithin | Reproduces, Field(discriminator="rule")
]
"""What one control must show for the relation to read the case."""


def checked_controls(controls: Sequence[ControlRequirement], *, accepts_paired_shift: bool) -> None:
    """Raise `ValueError` for a control ID required twice, or a `paired_shift` without a reference."""

    seen: set[str] = set()
    for requirement in controls:
        if requirement.control_id in seen:
            raise ValueError(f"control {requirement.control_id!r} is required twice")
        seen.add(requirement.control_id)
        if isinstance(requirement, PairedShift) and not accepts_paired_shift:
            raise ValueError(
                f"control {requirement.control_id!r} is a paired_shift, which needs a "
                "reference arm this relation's cases do not have"
            )


def distinct_levels(factor: str, baseline: SettingValue, substituted: SettingValue) -> None:
    """Raise `ValueError` when a substitution would not change `factor`."""

    if scalar_key(baseline) == scalar_key(substituted):
        raise ValueError(
            f"the substituted value {substituted!r} of {factor!r} equals the baseline value"
        )


def same_substitution(
    batch: RunPair,
    *,
    metric: str,
    factor: str,
    baseline_value: SettingValue,
    substituted_value: SettingValue,
) -> bool:
    """Whether `batch` measures `metric` and substitutes exactly these levels of `factor`."""

    return (
        batch.metric == metric
        and batch.factor == factor
        and scalar_key(batch.baseline_value) == scalar_key(baseline_value)
        and scalar_key(batch.substituted_value) == scalar_key(substituted_value)
    )


def is_binary(sample: float) -> bool:
    return sample in (0.0, 1.0)


def _passes_paired_shift(
    requirement: PairedShift, control: ControlRuns, reference: Sequence[Run]
) -> bool:
    references = {run.pairing_key: run for run in reference}
    controls = {run.pairing_key: run for run in control.runs}
    if len(controls) != len(control.runs) or controls.keys() != references.keys():
        return False
    for key, control_run in controls.items():
        reference_run = references[key]
        if control_run.value is None or reference_run.value is None:
            return False
        control_value = exact(control_run.value)
        reference_value = exact(reference_run.value)
        if requirement.reference_within is not None and not requirement.reference_within.contains(
            reference_value
        ):
            return False
        if requirement.control_within is not None and not requirement.control_within.contains(
            control_value
        ):
            return False
        shift = control_value - reference_value
        signed = shift if requirement.direction == "increase" else -shift
        if signed < exact(requirement.min_shift):
            return False
    return True


def _passes_pooled_count(requirement: PooledCountWithin, control: ControlRuns) -> bool:
    samples: list[float] = []
    for run in control.runs:
        if run.value is None or not run.samples or not all(map(is_binary, run.samples)):
            return False
        samples.extend(run.samples)
    if len(samples) != requirement.trials:
        return False
    return requirement.count.contains(Fraction(sum(1 for sample in samples if sample == 1.0)))


def _reproduces(requirement: Reproduces, control: ControlRuns) -> bool:
    if len(control.runs) != 1:
        return False
    (run,) = control.runs
    if run.value is None:
        return False
    if requirement.expected_samples is not None and run.samples != requirement.expected_samples:
        return False
    if (
        requirement.expected_sample_ids is not None
        and run.sample_ids != requirement.expected_sample_ids
    ):
        return False
    return (
        requirement.expected_evidence_digest is None
        or run.evidence_digest == requirement.expected_evidence_digest
    )


def _passes(
    requirement: ControlRequirement, control: ControlRuns, reference: Sequence[Run] | None
) -> bool:
    match requirement:
        case PairedShift():
            return reference is not None and _passes_paired_shift(requirement, control, reference)
        case ValueWithin():
            return all(
                run.value is not None and requirement.band.contains(exact(run.value))
                for run in control.runs
            )
        case PooledCountWithin():
            return _passes_pooled_count(requirement, control)
        case Reproduces():
            return _reproduces(requirement, control)


@dataclass(frozen=True, slots=True)
class GateState:
    """What the gate reads, merged over cases: every field is a set, and `combine` is union.

    `cases` holds every observed case ID; `rejected` the cases with another
    metric, a mismatched factor or level, or unusable samples;
    `not_reproduced` and `failed_controls` the `(case ID, control ID)` pairs
    whose control did not reproduce or failed; `incomplete` the cases with a
    read run that has an error.
    """

    cases: frozenset[str] = frozenset()
    rejected: frozenset[str] = frozenset()
    not_reproduced: frozenset[tuple[str, str]] = frozenset()
    failed_controls: frozenset[tuple[str, str]] = frozenset()
    incomplete: frozenset[str] = frozenset()

    def combine(self, other: GateState) -> GateState:
        """The union of both states, field by field."""

        return GateState(
            cases=self.cases | other.cases,
            rejected=self.rejected | other.rejected,
            not_reproduced=self.not_reproduced | other.not_reproduced,
            failed_controls=self.failed_controls | other.failed_controls,
            incomplete=self.incomplete | other.incomplete,
        )

    @property
    def clean(self) -> bool:
        """Whether nothing here stops the relation from deciding, cases aside."""

        return not (self.rejected or self.not_reproduced or self.failed_controls or self.incomplete)


EMPTY_GATE: Final[GateState] = GateState()


def rejected_case(case_id: str) -> GateState:
    """The gate state of a case the relation cannot read at all."""

    return GateState(cases=frozenset({case_id}), rejected=frozenset({case_id}))


def judged_case(
    case_id: str,
    requirements: Sequence[ControlRequirement],
    controls: Sequence[ControlRuns],
    *,
    reference: Sequence[Run] | None,
    incomplete: bool,
) -> GateState:
    """The gate state of a readable case: its controls judged, and whether a read run failed.

    A required control the case does not carry fails. `reference` is the
    case's reference arm, which only a `paired_shift` reads.
    """

    by_id: Mapping[str, ControlRuns] = {control.control_id: control for control in controls}
    not_reproduced: set[tuple[str, str]] = set()
    failed: set[tuple[str, str]] = set()
    for requirement in requirements:
        control = by_id.get(requirement.control_id)
        passed = control is not None and _passes(requirement, control, reference)
        if passed:
            continue
        key = (case_id, requirement.control_id)
        if isinstance(requirement, Reproduces):
            not_reproduced.add(key)
        else:
            failed.add(key)
    return GateState(
        cases=frozenset({case_id}),
        not_reproduced=frozenset(not_reproduced),
        failed_controls=frozenset(failed),
        incomplete=frozenset({case_id}) if incomplete else frozenset(),
    )


def _pairs(pairs: Iterable[tuple[str, str]]) -> str:
    return ", ".join(f"{case_id} ({control_id})" for case_id, control_id in sorted(pairs))


def gate(state: GateState) -> Decided | None:
    """The gate's decision on `state`, or `None` when the relation may decide.

    Every gate decision is `Inconclusive` with no statistic. Its basis is the
    first cause in precedence order: `no_cases`, `rejected_cases`,
    `baseline_not_reproduced`, `controls_failed`, `incomplete_runs`.
    """

    basis: GateBasis
    if not state.cases:
        basis, note = "no_cases", "no case was observed"
    elif state.rejected:
        basis, note = "rejected_cases", f"rejected cases: {', '.join(sorted(state.rejected))}"
    elif state.not_reproduced:
        basis, note = (
            "baseline_not_reproduced",
            f"not reproduced: {_pairs(state.not_reproduced)}",
        )
    elif state.failed_controls:
        basis, note = "controls_failed", f"failed controls: {_pairs(state.failed_controls)}"
    elif state.incomplete:
        basis, note = (
            "incomplete_runs",
            f"cases with a failed or unpaired run: {', '.join(sorted(state.incomplete))}",
        )
    else:
        return None
    return Decided(outcome=Inconclusive(), basis=basis, note=note)


def out_of_range(what: str, value: Fraction) -> Decided:
    """`Inconclusive` for a statistic too large to report as a finite float."""

    return Decided(
        outcome=Inconclusive(),
        basis=NUMERICAL_RANGE,
        note=f"{what} {value} is too large to report as a finite number",
    )


def every_case(cases: Iterable[str], detail: str) -> Violated:
    """A violation every case witnesses, with one shared detail: an aggregate keeps its batch."""

    return Violated(
        witnesses=tuple(Witness(case_id=case_id, detail=detail) for case_id in sorted(cases))
    )


def grouped_witnesses(details: Iterable[tuple[str, str]]) -> Violated:
    """A violation with one witness per case, joining that case's sorted details."""

    by_case: dict[str, list[str]] = {}
    for case_id, detail in details:
        by_case.setdefault(case_id, []).append(detail)
    return Violated(
        witnesses=tuple(
            Witness(case_id=case_id, detail="; ".join(sorted(by_case[case_id])))
            for case_id in sorted(by_case)
        )
    )


@dataclass(frozen=True, slots=True)
class BandTally:
    """Run values read against a band: their exact sum and count, and the runs outside it.

    `outside` holds `(case ID, run ID, value)` for each run whose value lies
    outside the band; `each` reads it, `mean` reads the sum and count.
    """

    total: Fraction = Fraction(0)
    count: int = 0
    outside: frozenset[tuple[str, str, float]] = frozenset()

    def combine(self, other: BandTally) -> BandTally:
        """Add sums and counts; unite the out-of-band runs."""

        return BandTally(
            total=self.total + other.total,
            count=self.count + other.count,
            outside=self.outside | other.outside,
        )


EMPTY_TALLY: Final[BandTally] = BandTally()


def tally(case_id: str, runs: Iterable[Run], band: Band) -> BandTally:
    """The tally of `runs`, each of which has a value."""

    total = Fraction(0)
    count = 0
    outside: set[tuple[str, str, float]] = set()
    for run in runs:
        assert run.value is not None
        value = exact(run.value)
        total += value
        count += 1
        if not band.contains(value):
            outside.add((case_id, run.run_id, run.value))
    return BandTally(total=total, count=count, outside=frozenset(outside))


def decide_band(
    quantifier: Quantifier, band: Band, counts: BandTally, cases: frozenset[str]
) -> Decided:
    """Decide a band over gated runs: their exact mean, or each value, inclusive bounds.

    `mean` reports the mean as the statistic and, when it is outside the
    band, names every case; `each` reports no statistic and names the cases
    with a run outside the band.
    """

    if quantifier == "each":
        if not counts.outside:
            return Decided(
                outcome=Holds(),
                basis="within_band",
                note=f"all {counts.count} run values lie in {band.describe()}",
            )
        return Decided(
            outcome=grouped_witnesses(
                (case_id, f"run {run_id}: {value!r} outside {band.describe()}")
                for case_id, run_id, value in counts.outside
            ),
            basis="outside_band",
            note=f"{len(counts.outside)} of {counts.count} run values lie outside "
            f"{band.describe()}",
        )
    if counts.count == 0:
        return Decided(outcome=Inconclusive(), basis="no_runs", note="no run value was read")
    mean = counts.total / counts.count
    statistic = reported(mean)
    if statistic is None:
        return out_of_range("the mean", mean)
    note = f"the mean of {counts.count} run values is {show(mean)}; band {band.describe()}"
    if band.contains(mean):
        return Decided(outcome=Holds(), basis="within_band", note=note, statistic=statistic)
    return Decided(
        outcome=every_case(cases, f"mean {show(mean)} outside {band.describe()}"),
        basis="outside_band",
        note=note,
        statistic=statistic,
    )
