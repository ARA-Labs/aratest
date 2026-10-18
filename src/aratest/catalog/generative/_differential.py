"""`differential`: substituting one configuration value moves the metric by a declared effect.

The case is a `RunPair`: baseline and substituted runs of one factor, paired
by unit and repetition. The statistic is the exact mean over pairs of the
substituted value minus the baseline value. It holds when that mean, with its
sign flipped for `decrease`, is at least `min_effect`; otherwise every case
witnesses the violation, since the mean is an aggregate of the batch.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import ClassVar, Final

from pydantic import BaseModel, model_validator

from aratest.catalog.cases import RunPair, SettingValue, Text
from aratest.catalog.generative._common import (
    EMPTY_GATE,
    ControlRequirement,
    GateState,
    NonNegative,
    ShiftDirection,
    checked_controls,
    distinct_levels,
    every_case,
    exact,
    gate,
    judged_case,
    out_of_range,
    rejected_case,
    reported,
    same_substitution,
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
)


class DifferentialDomain(BaseModel, frozen=True, extra="forbid"):
    """The metric, the substitution, the expected direction and least effect, and controls."""

    metric: Text
    factor: Text
    baseline_value: SettingValue
    substituted_value: SettingValue
    direction: ShiftDirection
    min_effect: NonNegative
    controls: tuple[ControlRequirement, ...] = ()

    @model_validator(mode="after")
    def _identity(self) -> DifferentialDomain:
        distinct_levels(self.factor, self.baseline_value, self.substituted_value)
        checked_controls(self.controls, accepts_paired_shift=False)
        return self


@dataclass(frozen=True, slots=True)
class DifferentialState:
    """The gate state and the exact sum and count of the paired differences."""

    gate: GateState = EMPTY_GATE
    total: Fraction = Fraction(0)
    count: int = 0


class Differential(MonoidalRelation[DifferentialDomain, RunPair, DifferentialState]):
    """The `differential` relation over `RunPair` cases, in monoid form."""

    __slots__ = ()

    kind: ClassVar[str] = "differential"
    version: ClassVar[str] = "1"
    domain_model: type[DifferentialDomain] = DifferentialDomain
    case_model: type[RunPair] = RunPair

    def bind(
        self, claim_id: str, domain: DifferentialDomain, art: Artifact
    ) -> Binding[DifferentialDomain, RunPair]:
        """Bind nothing from the artifact: the domain is the whole claim."""

        return Binding[DifferentialDomain, RunPair](
            claim_id=claim_id, revision=art.revision, domain=domain
        )

    def observe(
        self, binding: Binding[DifferentialDomain, RunPair], case: Case[RunPair]
    ) -> DifferentialState:
        """Gate one case and add its paired differences; another substitution rejects it."""

        domain = binding.domain
        batch = case.value
        if not same_substitution(
            batch,
            metric=domain.metric,
            factor=domain.factor,
            baseline_value=domain.baseline_value,
            substituted_value=domain.substituted_value,
        ):
            return DifferentialState(gate=rejected_case(case.case_id))
        case_gate = judged_case(
            case.case_id,
            domain.controls,
            batch.controls,
            reference=None,
            incomplete=any(
                pair.baseline.value is None or pair.substituted.value is None
                for pair in batch.pairs
            ),
        )
        if not case_gate.clean:
            return DifferentialState(gate=case_gate)
        total = Fraction(0)
        for pair in batch.pairs:
            assert pair.baseline.value is not None and pair.substituted.value is not None
            total += exact(pair.substituted.value) - exact(pair.baseline.value)
        return DifferentialState(gate=case_gate, total=total, count=len(batch.pairs))

    def empty(self, domain: DifferentialDomain) -> DifferentialState:
        """No observation."""

        return DifferentialState()

    def combine(self, left: DifferentialState, right: DifferentialState) -> DifferentialState:
        """Unite the gate states and add the sums and counts."""

        return DifferentialState(
            gate=left.gate.combine(right.gate),
            total=left.total + right.total,
            count=left.count + right.count,
        )

    def decide(self, domain: DifferentialDomain, state: DifferentialState) -> Decided:
        """Gate, then compare the signed mean difference with `min_effect`."""

        gated = gate(state.gate)
        if gated is not None:
            return gated
        if state.count == 0:
            return Decided(outcome=Inconclusive(), basis="no_runs", note="no pair was read")
        mean = state.total / state.count
        statistic = reported(mean)
        if statistic is None:
            return out_of_range("the mean paired difference", mean)
        signed = mean if domain.direction == "increase" else -mean
        effect = exact(domain.min_effect)
        note = (
            f"substituting {domain.factor}={domain.substituted_value!r} for "
            f"{domain.baseline_value!r} changes {domain.metric} by {show(mean)} on average "
            f"over {state.count} pairs; expected a {domain.direction} of at least {show(effect)}"
        )
        if signed >= effect:
            return Decided(outcome=Holds(), basis="effect", note=note, statistic=statistic)
        return Decided(
            outcome=every_case(
                state.gate.cases,
                f"mean difference {show(mean)}; expected a {domain.direction} of at least "
                f"{show(effect)}",
            ),
            basis="no_effect",
            note=note,
            statistic=statistic,
        )


DIFFERENTIAL: Final[Differential] = Differential()
"""The installed `differential` relation."""
