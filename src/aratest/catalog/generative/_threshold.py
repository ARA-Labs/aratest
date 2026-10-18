"""`threshold`: under an imposed null, the rejection rate stays in a band, beside a positive control.

The case is a `NullBatch`: runs with `null_factor` set to `null_level`, where
the property expects no effect, and controls. The domain must require a
positive control, one that expects a positive response: a `value_within`
control whose band has a lower bound above zero. A `pooled_count_within`
null diagnostic may sit beside it but does not replace it. A
failed positive control makes the relation inconclusive however the null
runs came out, because the gate runs first. Then the exact mean of the null
runs (`mean`) or every null run (`each`) is compared with `band`, bounds
included.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Final

from pydantic import BaseModel, model_validator

from aratest.catalog.cases import NullBatch, SettingValue, Text, scalar_key
from aratest.catalog.generative._common import (
    EMPTY_GATE,
    EMPTY_TALLY,
    Band,
    BandTally,
    ControlRequirement,
    GateState,
    Quantifier,
    ValueWithin,
    checked_controls,
    decide_band,
    gate,
    judged_case,
    rejected_case,
    tally,
)
from aratest.claims import Artifact, Binding, Case, Decided, MonoidalRelation


def _is_positive(requirement: ControlRequirement) -> bool:
    """A `value_within` whose band demands a response above zero.

    A `pooled_count_within` is a calibration diagnostic over null trials, so
    it never counts as the positive control, whatever its band.
    """

    if isinstance(requirement, ValueWithin):
        return requirement.band.lower is not None and requirement.band.lower > 0
    return False


class ThresholdDomain(BaseModel, frozen=True, extra="forbid"):
    """The metric, the null setting, the band, and the controls, a positive control among them."""

    metric: Text
    null_factor: Text
    null_level: SettingValue
    quantifier: Quantifier
    band: Band
    controls: tuple[ControlRequirement, ...]

    @model_validator(mode="after")
    def _positive_control(self) -> ThresholdDomain:
        checked_controls(self.controls, accepts_paired_shift=False)
        if not any(_is_positive(requirement) for requirement in self.controls):
            raise ValueError(
                "a threshold needs a positive control: a value_within control whose "
                "band has a lower bound above zero"
            )
        return self


@dataclass(frozen=True, slots=True)
class ThresholdState:
    """The gate state and the null runs read against the band."""

    gate: GateState = EMPTY_GATE
    band: BandTally = EMPTY_TALLY


class Threshold(MonoidalRelation[ThresholdDomain, NullBatch, ThresholdState]):
    """The `threshold` relation over `NullBatch` cases, in monoid form."""

    __slots__ = ()

    kind: ClassVar[str] = "threshold"
    version: ClassVar[str] = "1"
    domain_model: type[ThresholdDomain] = ThresholdDomain
    case_model: type[NullBatch] = NullBatch

    def bind(
        self, claim_id: str, domain: ThresholdDomain, art: Artifact
    ) -> Binding[ThresholdDomain, NullBatch]:
        """Bind nothing from the artifact: the domain is the whole claim."""

        return Binding[ThresholdDomain, NullBatch](
            claim_id=claim_id, revision=art.revision, domain=domain
        )

    def observe(
        self, binding: Binding[ThresholdDomain, NullBatch], case: Case[NullBatch]
    ) -> ThresholdState:
        """Gate one case and read its null runs; another null setting rejects it."""

        domain = binding.domain
        batch = case.value
        level = scalar_key(domain.null_level)
        matches = (
            batch.metric == domain.metric
            and batch.null_factor == domain.null_factor
            and scalar_key(batch.null_level) == level
            and all(
                (setting := run.setting.get(domain.null_factor)) is not None
                and scalar_key(setting) == level
                for run in batch.null_runs
            )
        )
        if not matches:
            return ThresholdState(gate=rejected_case(case.case_id))
        case_gate = judged_case(
            case.case_id,
            domain.controls,
            batch.controls,
            reference=None,
            incomplete=any(run.value is None for run in batch.null_runs),
        )
        if not case_gate.clean:
            return ThresholdState(gate=case_gate)
        return ThresholdState(
            gate=case_gate, band=tally(case.case_id, batch.null_runs, domain.band)
        )

    def empty(self, domain: ThresholdDomain) -> ThresholdState:
        """No observation."""

        return ThresholdState()

    def combine(self, left: ThresholdState, right: ThresholdState) -> ThresholdState:
        """Unite the gate states and add the tallies."""

        return ThresholdState(
            gate=left.gate.combine(right.gate), band=left.band.combine(right.band)
        )

    def decide(self, domain: ThresholdDomain, state: ThresholdState) -> Decided:
        """Gate, then compare the null runs' mean or each value with the band."""

        gated = gate(state.gate)
        if gated is not None:
            return gated
        return decide_band(domain.quantifier, domain.band, state.band, state.gate.cases)


THRESHOLD: Final[Threshold] = Threshold()
"""The installed `threshold` relation."""
