"""`equivalence`: substituting one configuration value changes a paired rate by less than a margin.

The case is a `RunPair` whose runs carry binary per-sample outcomes, aligned
by sample ID across the two arms. Over every aligned sample the relation
counts `n11`, `n10` (substituted 1, baseline 0), `n01`, and `n00`. The
statistic is `delta = (n10 - n01) / n`, exactly. Each discordance probability
gets a two-sided Clopper-Pearson interval at `confidence`, and the union
bound `[L10 - U01, U10 - L01]` covers the change in rate with probability at
least `2 * confidence - 1` (0.95 at the default 0.975); it is not a
simultaneous interval at `confidence`.

All comparisons with the margin are strict: `-margin < L` and `U < margin`
holds, `U < -margin` or `L > margin` is violated, and anything else,
including an interval that touches the margin, is inconclusive for
insufficient precision. Because the endpoints are floating-point
approximations, an endpoint within `1e-9` of `-margin` or `margin` is
inconclusive too: a numerical safeguard, not a scientific tolerance.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Annotated, ClassVar, Final

from pydantic import BaseModel, Field, model_validator

from aratest.catalog.cases import RunPair, SettingValue, Text
from aratest.catalog.generative._common import (
    EMPTY_GATE,
    ControlRequirement,
    GateState,
    Positive,
    checked_controls,
    distinct_levels,
    every_case,
    gate,
    is_binary,
    judged_case,
    rejected_case,
    same_substitution,
    show,
)
from aratest.catalog.generative._exact_interval import (
    IntervalNumericalError,
    clopper_pearson,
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

DECISION_GUARD: Final[float] = 1e-9
"""How close an endpoint may come to a margin boundary before the decision is withheld."""

type MarginalConfidence = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0.5, lt=1)]
"""The confidence of each of the two marginal intervals."""


class EquivalenceDomain(BaseModel, frozen=True, extra="forbid"):
    """The metric, the substitution, the margin, the marginal confidence, and controls."""

    metric: Text
    factor: Text
    baseline_value: SettingValue
    substituted_value: SettingValue
    margin: Positive
    confidence: MarginalConfidence = 0.975
    controls: tuple[ControlRequirement, ...] = ()

    @model_validator(mode="after")
    def _identity(self) -> EquivalenceDomain:
        distinct_levels(self.factor, self.baseline_value, self.substituted_value)
        checked_controls(self.controls, accepts_paired_shift=False)
        return self


@dataclass(frozen=True, slots=True)
class EquivalenceState:
    """The gate state and the four joint outcome counts over aligned samples."""

    gate: GateState = EMPTY_GATE
    n11: int = 0
    n10: int = 0
    n01: int = 0
    n00: int = 0

    @property
    def n(self) -> int:
        """Every aligned sample."""

        return self.n11 + self.n10 + self.n01 + self.n00


def _usable(batch: RunPair) -> bool:
    """Every pair carries nonempty, equal-length, binary samples under identical sample IDs."""

    for pair in batch.pairs:
        baseline, substituted = pair.baseline, pair.substituted
        if not baseline.samples or baseline.sample_ids != substituted.sample_ids:
            return False
        if len(baseline.samples) != len(substituted.samples):
            return False
        if not all(map(is_binary, (*baseline.samples, *substituted.samples))):
            return False
    return True


def _counts(batch: RunPair, case_gate: GateState) -> EquivalenceState:
    n11 = n10 = n01 = n00 = 0
    for pair in batch.pairs:
        for baseline, substituted in zip(
            pair.baseline.samples, pair.substituted.samples, strict=True
        ):
            if substituted == 1.0 and baseline == 1.0:
                n11 += 1
            elif substituted == 1.0:
                n10 += 1
            elif baseline == 1.0:
                n01 += 1
            else:
                n00 += 1
    return EquivalenceState(gate=case_gate, n11=n11, n10=n10, n01=n01, n00=n00)


def _near(value: float, boundaries: tuple[float, float]) -> bool:
    return any(abs(value - boundary) <= DECISION_GUARD for boundary in boundaries)


class Equivalence(MonoidalRelation[EquivalenceDomain, RunPair, EquivalenceState]):
    """The `equivalence` relation over `RunPair` cases, in monoid form."""

    __slots__ = ()

    kind: ClassVar[str] = "equivalence"
    version: ClassVar[str] = "1"
    domain_model: type[EquivalenceDomain] = EquivalenceDomain
    case_model: type[RunPair] = RunPair

    def bind(
        self, claim_id: str, domain: EquivalenceDomain, art: Artifact
    ) -> Binding[EquivalenceDomain, RunPair]:
        """Bind nothing from the artifact: the domain is the whole claim."""

        return Binding[EquivalenceDomain, RunPair](
            claim_id=claim_id, revision=art.revision, domain=domain
        )

    def observe(
        self, binding: Binding[EquivalenceDomain, RunPair], case: Case[RunPair]
    ) -> EquivalenceState:
        """Gate one case and count its aligned binary outcomes.

        A failed run makes the case incomplete before its samples are read,
        so a recorded execution failure is not mistaken for malformed
        samples. Another substitution, or samples that are empty, not
        binary, or not aligned by sample ID, reject the case.
        """

        domain = binding.domain
        batch = case.value
        if not same_substitution(
            batch,
            metric=domain.metric,
            factor=domain.factor,
            baseline_value=domain.baseline_value,
            substituted_value=domain.substituted_value,
        ):
            return EquivalenceState(gate=rejected_case(case.case_id))
        incomplete = any(
            pair.baseline.value is None or pair.substituted.value is None for pair in batch.pairs
        )
        if not incomplete and not _usable(batch):
            return EquivalenceState(gate=rejected_case(case.case_id))
        case_gate = judged_case(
            case.case_id, domain.controls, batch.controls, reference=None, incomplete=incomplete
        )
        if not case_gate.clean:
            return EquivalenceState(gate=case_gate)
        return _counts(batch, case_gate)

    def empty(self, domain: EquivalenceDomain) -> EquivalenceState:
        """No observation."""

        return EquivalenceState()

    def combine(self, left: EquivalenceState, right: EquivalenceState) -> EquivalenceState:
        """Unite the gate states and add the counts."""

        return EquivalenceState(
            gate=left.gate.combine(right.gate),
            n11=left.n11 + right.n11,
            n10=left.n10 + right.n10,
            n01=left.n01 + right.n01,
            n00=left.n00 + right.n00,
        )

    def decide(self, domain: EquivalenceDomain, state: EquivalenceState) -> Decided:
        """Gate, then compare the union-bound interval for the change in rate with the margin."""

        gated = gate(state.gate)
        if gated is not None:
            return gated
        n = state.n
        if n == 0:
            return Decided(outcome=Inconclusive(), basis="no_runs", note="no sample was read")
        delta = Fraction(state.n10 - state.n01, n)
        statistic = float(delta)
        counts = f"n11={state.n11}, n10={state.n10}, n01={state.n01}, n00={state.n00}"
        try:
            lower10, upper10 = clopper_pearson(state.n10, n, domain.confidence)
            lower01, upper01 = clopper_pearson(state.n01, n, domain.confidence)
        except IntervalNumericalError as error:
            return Decided(
                outcome=Inconclusive(),
                basis="numerical_error",
                note=f"{counts}; delta={show(delta)}; the interval failed: {error}",
                statistic=statistic,
            )
        lower = lower10 - upper01
        upper = upper10 - lower01
        margin = domain.margin
        note = (
            f"{counts}; delta={show(delta)}; interval [{lower!r}, {upper!r}] at coverage "
            f">= {2 * domain.confidence - 1!r}; margin {margin!r}"
        )
        if _near(lower, (-margin, margin)) or _near(upper, (-margin, margin)):
            return Decided(
                outcome=Inconclusive(), basis="numerical_guard", note=note, statistic=statistic
            )
        if -margin < lower and upper < margin:
            return Decided(outcome=Holds(), basis="equivalent", note=note, statistic=statistic)
        if upper < -margin or lower > margin:
            direction = "lower" if upper < -margin else "higher"
            return Decided(
                outcome=every_case(
                    state.gate.cases,
                    f"interval [{lower!r}, {upper!r}] lies beyond the margin {margin!r}",
                ),
                basis=f"materially_{direction}",
                note=note,
                statistic=statistic,
            )
        return Decided(
            outcome=Inconclusive(), basis="insufficient_precision", note=note, statistic=statistic
        )


EQUIVALENCE: Final[Equivalence] = Equivalence()
"""The installed `equivalence` relation."""
