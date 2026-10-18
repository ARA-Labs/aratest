"""`invariant`: varying a nuisance factor leaves a statistic of the runs in a band or tolerance.

The case is a `RunBatch`: the reference configuration rerun, and treatment
runs that vary a nuisance factor such as the seed or the row order. The
domain's `statistic` picks what is decided:

- `mean`: the exact mean of the read runs lies in `band`;
- `each`: every read run's value lies in `band`;
- `paired_delta_mean`: the exact mean of treatment minus reference, paired by
  `(unit, repetition)`, lies in `band`; with no band it is only reported;
- `paired_agreement`: the fraction of treatment runs within
  `relative_tolerance * |reference| + absolute_tolerance` of their reference
  is at least `minimum_agreement`;
- `max_deviation`: the largest `|treatment - reference|` is below
  `absolute_tolerance`; equal to it is inconclusive.

`mean` and `each` read the treatment runs, and the reference runs too when
`include_reference` is set. The paired statistics read every treatment run
and its reference partner; `include_reference` does not apply to them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import ClassVar, Final, Literal

from pydantic import BaseModel, model_validator

from aratest.catalog.cases import Run, RunBatch, Text
from aratest.catalog.generative._common import (
    EMPTY_GATE,
    EMPTY_TALLY,
    Band,
    BandTally,
    ControlRequirement,
    GateState,
    NonNegative,
    Proportion,
    checked_controls,
    decide_band,
    every_case,
    exact,
    gate,
    grouped_witnesses,
    judged_case,
    out_of_range,
    rejected_case,
    reported,
    show,
    tally,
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

InvariantStatistic = Literal[
    "mean", "each", "paired_delta_mean", "paired_agreement", "max_deviation"
]
"""The statistic of the runs an `invariant` claim bounds."""

_PAIRED: Final[frozenset[InvariantStatistic]] = frozenset(
    {"paired_delta_mean", "paired_agreement", "max_deviation"}
)

_PARAMETERS: Final[dict[InvariantStatistic, frozenset[str]]] = {
    "mean": frozenset({"band"}),
    "each": frozenset({"band"}),
    "paired_delta_mean": frozenset({"band"}),
    "paired_agreement": frozenset(
        {"relative_tolerance", "absolute_tolerance", "minimum_agreement"}
    ),
    "max_deviation": frozenset({"absolute_tolerance"}),
}
"""The optional parameters each statistic reads; the others must stay unset."""

_REQUIRED: Final[dict[InvariantStatistic, frozenset[str]]] = {
    "mean": frozenset({"band"}),
    "each": frozenset({"band"}),
    "paired_delta_mean": frozenset(),
    "paired_agreement": frozenset(
        {"relative_tolerance", "absolute_tolerance", "minimum_agreement"}
    ),
    "max_deviation": frozenset({"absolute_tolerance"}),
}


class InvariantDomain(BaseModel, frozen=True, extra="forbid"):
    """What an `invariant` claim bounds, and the controls it requires.

    Each statistic requires exactly the parameters it reads, and refuses any
    other one: `band` for `mean` and `each` (optional for
    `paired_delta_mean`), the two tolerances and `minimum_agreement` for
    `paired_agreement`, and a positive `absolute_tolerance` for
    `max_deviation`. `include_reference` applies to `mean` and `each`; the
    paired statistics always read the reference as the partner, so they
    refuse `include_reference: false`.
    """

    metric: Text
    statistic: InvariantStatistic
    include_reference: bool = True
    band: Band | None = None
    relative_tolerance: NonNegative | None = None
    absolute_tolerance: NonNegative | None = None
    minimum_agreement: Proportion | None = None
    controls: tuple[ControlRequirement, ...] = ()

    @model_validator(mode="after")
    def _parameters(self) -> InvariantDomain:
        reads = _PARAMETERS[self.statistic]
        for name in sorted(_PARAMETERS["paired_agreement"] | {"band"}):
            given = getattr(self, name) is not None
            if given and name not in reads:
                raise ValueError(f"statistic {self.statistic!r} does not read {name!r}")
            if not given and name in _REQUIRED[self.statistic]:
                raise ValueError(f"statistic {self.statistic!r} requires {name!r}")
        if self.statistic in _PAIRED and not self.include_reference:
            raise ValueError(
                f"statistic {self.statistic!r} always pairs with the reference; "
                "include_reference does not apply"
            )
        if self.statistic == "max_deviation" and self.absolute_tolerance == 0:
            raise ValueError("max_deviation needs a positive absolute_tolerance")
        checked_controls(self.controls, accepts_paired_shift=True)
        return self


@dataclass(frozen=True, slots=True)
class InvariantState:
    """The merged observations of an `invariant` claim; each statistic reads its own fields.

    `band` holds the read runs for `mean` and `each`. `agreeing` and
    `registered` count treatment pairs for `paired_agreement`, and
    `disagreeing` holds `(case ID, run ID)` of each pair outside the
    tolerance. `delta_total` and `delta_count` sum treatment minus reference.
    `max_deviation` is the largest `|treatment - reference|`, or `None`
    before any pair, and `max_cases` the cases that attain it.
    """

    gate: GateState = EMPTY_GATE
    band: BandTally = EMPTY_TALLY
    agreeing: int = 0
    registered: int = 0
    disagreeing: frozenset[tuple[str, str]] = frozenset()
    delta_total: Fraction = Fraction(0)
    delta_count: int = 0
    max_deviation: Fraction | None = None
    max_cases: frozenset[str] = frozenset()


def _larger(
    left: tuple[Fraction | None, frozenset[str]], right: tuple[Fraction | None, frozenset[str]]
) -> tuple[Fraction | None, frozenset[str]]:
    """The larger deviation with the cases attaining it; a tie unites the cases."""

    if left[0] is None:
        return right
    if right[0] is None or left[0] > right[0]:
        return left
    if right[0] > left[0]:
        return right
    return left[0], left[1] | right[1]


def _pairs(batch: RunBatch) -> tuple[tuple[Run, Run], ...] | None:
    """Each treatment run with its reference partner, or `None` when a partner is missing."""

    references = {run.pairing_key: run for run in batch.reference}
    paired: list[tuple[Run, Run]] = []
    for treatment in batch.treatment:
        reference = references.get(treatment.pairing_key)
        if reference is None:
            return None
        paired.append((treatment, reference))
    return tuple(paired)


def _paired_state(
    domain: InvariantDomain, case_id: str, pairs: Sequence[tuple[Run, Run]]
) -> InvariantState:
    agreeing = 0
    disagreeing: set[tuple[str, str]] = set()
    delta_total = Fraction(0)
    deviation: Fraction | None = None
    for treatment, reference in pairs:
        assert treatment.value is not None and reference.value is not None
        delta = exact(treatment.value) - exact(reference.value)
        delta_total += delta
        if deviation is None or abs(delta) > deviation:
            deviation = abs(delta)
        if domain.statistic == "paired_agreement":
            assert domain.relative_tolerance is not None and domain.absolute_tolerance is not None
            allowed = exact(domain.relative_tolerance) * abs(exact(reference.value)) + exact(
                domain.absolute_tolerance
            )
            if abs(delta) <= allowed:
                agreeing += 1
            else:
                disagreeing.add((case_id, treatment.run_id))
    case_gate = GateState(cases=frozenset({case_id}))
    match domain.statistic:
        case "paired_delta_mean":
            return InvariantState(gate=case_gate, delta_total=delta_total, delta_count=len(pairs))
        case "paired_agreement":
            return InvariantState(
                gate=case_gate,
                agreeing=agreeing,
                registered=len(pairs),
                disagreeing=frozenset(disagreeing),
            )
        case _:
            return InvariantState(
                gate=case_gate, max_deviation=deviation, max_cases=frozenset({case_id})
            )


def _decide_delta(domain: InvariantDomain, state: InvariantState) -> Decided:
    if state.delta_count == 0:
        return Decided(outcome=Inconclusive(), basis="no_runs", note="no pair was read")
    mean = state.delta_total / state.delta_count
    statistic = reported(mean)
    if statistic is None:
        return out_of_range("the mean paired difference", mean)
    note = f"the mean of {state.delta_count} paired differences is {show(mean)}"
    if domain.band is None:
        return Decided(
            outcome=Inconclusive(),
            basis="descriptive",
            note=f"{note}; no band is declared",
            statistic=statistic,
        )
    note = f"{note}; band {domain.band.describe()}"
    if domain.band.contains(mean):
        return Decided(outcome=Holds(), basis="within_band", note=note, statistic=statistic)
    return Decided(
        outcome=every_case(
            state.gate.cases,
            f"mean paired difference {show(mean)} outside {domain.band.describe()}",
        ),
        basis="outside_band",
        note=note,
        statistic=statistic,
    )


def _decide_agreement(domain: InvariantDomain, state: InvariantState) -> Decided:
    assert domain.minimum_agreement is not None
    if state.registered == 0:
        return Decided(outcome=Inconclusive(), basis="no_runs", note="no pair was read")
    fraction = Fraction(state.agreeing, state.registered)
    note = (
        f"{state.agreeing} of {state.registered} treatment runs agree with their reference; "
        f"at least {domain.minimum_agreement!r} required"
    )
    if fraction >= exact(domain.minimum_agreement):
        return Decided(outcome=Holds(), basis="agreement", note=note, statistic=float(fraction))
    return Decided(
        outcome=grouped_witnesses(
            (case_id, f"run {run_id} disagrees with its reference")
            for case_id, run_id in state.disagreeing
        ),
        basis="disagreement",
        note=note,
        statistic=float(fraction),
    )


def _decide_deviation(domain: InvariantDomain, state: InvariantState) -> Decided:
    assert domain.absolute_tolerance is not None
    deviation = state.max_deviation
    if deviation is None:
        return Decided(outcome=Inconclusive(), basis="no_runs", note="no pair was read")
    statistic = reported(deviation)
    if statistic is None:
        return out_of_range("the largest deviation", deviation)
    tolerance = exact(domain.absolute_tolerance)
    note = f"the largest |treatment - reference| is {show(deviation)}; tolerance {show(tolerance)}"
    if deviation < tolerance:
        return Decided(outcome=Holds(), basis="within_tolerance", note=note, statistic=statistic)
    if deviation == tolerance:
        return Decided(outcome=Inconclusive(), basis="at_tolerance", note=note, statistic=statistic)
    return Decided(
        outcome=Violated(
            witnesses=tuple(
                Witness(case_id=case_id, detail=f"|treatment - reference| = {show(deviation)}")
                for case_id in sorted(state.max_cases)
            )
        ),
        basis="beyond_tolerance",
        note=note,
        statistic=statistic,
    )


class Invariant(MonoidalRelation[InvariantDomain, RunBatch, InvariantState]):
    """The `invariant` relation over `RunBatch` cases, in monoid form."""

    __slots__ = ()

    kind: ClassVar[str] = "invariant"
    version: ClassVar[str] = "1"
    domain_model: type[InvariantDomain] = InvariantDomain
    case_model: type[RunBatch] = RunBatch

    def bind(
        self, claim_id: str, domain: InvariantDomain, art: Artifact
    ) -> Binding[InvariantDomain, RunBatch]:
        """Bind nothing from the artifact: the domain is the whole claim."""

        return Binding[InvariantDomain, RunBatch](
            claim_id=claim_id, revision=art.revision, domain=domain
        )

    def observe(
        self, binding: Binding[InvariantDomain, RunBatch], case: Case[RunBatch]
    ) -> InvariantState:
        """Gate one case and add its runs to the statistic the domain reads."""

        domain = binding.domain
        batch = case.value
        if batch.metric != domain.metric:
            return InvariantState(gate=rejected_case(case.case_id))
        if domain.statistic in _PAIRED:
            pairs = _pairs(batch)
            read = () if pairs is None else tuple(run for pair in pairs for run in pair)
            incomplete = pairs is None or any(run.value is None for run in read)
        else:
            pairs = None
            read = (*batch.treatment, *(batch.reference if domain.include_reference else ()))
            incomplete = any(run.value is None for run in read)
        case_gate = judged_case(
            case.case_id,
            domain.controls,
            batch.controls,
            reference=batch.reference,
            incomplete=incomplete,
        )
        if not case_gate.clean:
            return InvariantState(gate=case_gate)
        if pairs is not None:
            return _paired_state(domain, case.case_id, pairs)
        assert domain.band is not None
        return InvariantState(gate=case_gate, band=tally(case.case_id, read, domain.band))

    def empty(self, domain: InvariantDomain) -> InvariantState:
        """No observation."""

        return InvariantState()

    def combine(self, left: InvariantState, right: InvariantState) -> InvariantState:
        """Add counts and sums, unite sets, and keep the larger deviation."""

        deviation, cases = _larger(
            (left.max_deviation, left.max_cases), (right.max_deviation, right.max_cases)
        )
        return InvariantState(
            gate=left.gate.combine(right.gate),
            band=left.band.combine(right.band),
            agreeing=left.agreeing + right.agreeing,
            registered=left.registered + right.registered,
            disagreeing=left.disagreeing | right.disagreeing,
            delta_total=left.delta_total + right.delta_total,
            delta_count=left.delta_count + right.delta_count,
            max_deviation=deviation,
            max_cases=cases,
        )

    def decide(self, domain: InvariantDomain, state: InvariantState) -> Decided:
        """Gate the merged state, then decide the domain's statistic."""

        gated = gate(state.gate)
        if gated is not None:
            return gated
        match domain.statistic:
            case "mean" | "each":
                assert domain.band is not None
                return decide_band(domain.statistic, domain.band, state.band, state.gate.cases)
            case "paired_delta_mean":
                return _decide_delta(domain, state)
            case "paired_agreement":
                return _decide_agreement(domain, state)
            case "max_deviation":
                return _decide_deviation(domain, state)


INVARIANT: Final[Invariant] = Invariant()
"""The installed `invariant` relation."""
