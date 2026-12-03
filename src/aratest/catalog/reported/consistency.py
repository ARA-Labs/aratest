"""`consistency`: the treatment compares to the baseline at every in-scope value."""

from __future__ import annotations

from typing import ClassVar, assert_never

from pydantic import BaseModel

from aratest.catalog.reported._cases import CellPair
from aratest.catalog.reported._domains import ConsistencyDomain
from aratest.catalog.reported._gate import comparison_detail, pair_outcome
from aratest.catalog.reported._pairing import (
    CaseOutsideDomain,
    PairResolution,
    Slot,
    position,
    reported_measurements,
    require_at,
    require_complete,
    resolve_slots,
    resolved_measurements,
)
from aratest.catalog.reported._tally import (
    PairMark,
    failing_witnesses,
    per_value,
    phrase,
    refinement_of,
    threshold,
    values_with,
)
from aratest.claims import (
    Artifact,
    Binding,
    Case,
    Decided,
    Holds,
    Inconclusive,
    MeasurementSet,
    MonoidalRelation,
    Refinement,
    Violated,
)


class ConsistencyState(BaseModel, frozen=True, extra="forbid"):
    """The marks of every observed in-scope pair."""

    marks: frozenset[PairMark] = frozenset()


class ConsistencyRelation(MonoidalRelation[ConsistencyDomain, CellPair, ConsistencyState]):
    """`treatment <comparator> baseline` at every `in_scope` value, or at least `min_pass` of them.

    Refined verdicts: `holds`, `inconclusive`, and `inconsistency` (a
    `Violated` whose witnesses are the failing pairs).
    """

    kind: ClassVar[str] = "consistency"
    version: ClassVar[str] = "2"
    domain_model: type[ConsistencyDomain] = ConsistencyDomain
    case_model: type[CellPair] = CellPair

    def resolve(self, domain: ConsistencyDomain, measurements: MeasurementSet) -> PairResolution:
        """One pair per `in_scope` value."""

        slots = [
            Slot(
                positions={domain.over: value},
                subject_role="treatment",
                subject_at={**domain.where, **domain.treatment, domain.over: value},
                reference_role="baseline",
                reference_at={**domain.where, **domain.baseline, domain.over: value},
            )
            for value in domain.in_scope
        ]
        return resolve_slots(measurements, domain.metric, slots)

    def bind(
        self, claim_id: str, domain: ConsistencyDomain, art: Artifact
    ) -> Binding[ConsistencyDomain, CellPair]:
        """Resolve every pair; raise `MissingEvidence` naming each operand that does not resolve."""

        claim = art.claim(claim_id)
        measurements = reported_measurements(self.kind, art)
        resolution = self.resolve(domain, measurements)
        require_complete(resolution)
        return Binding[ConsistencyDomain, CellPair](
            claim_id=claim_id,
            revision=art.revision,
            domain=domain,
            claim_statement=claim.statement,
            claim_conditions=claim.conditions,
            measurements=resolved_measurements(measurements, resolution.cases),
        )

    def observe(
        self, binding: Binding[ConsistencyDomain, CellPair], case: Case[CellPair]
    ) -> ConsistencyState:
        """Mark the pair's outcome at its `over` value."""

        domain = binding.domain
        pair = case.value
        value = position(self.kind, case.case_id, pair.subject, domain.over)
        if value not in domain.in_scope:
            raise CaseOutsideDomain(
                self.kind, case.case_id, f"{domain.over}={value!r} is not in scope"
            )
        require_at(
            self.kind,
            case.case_id,
            "treatment",
            pair.subject,
            domain.metric,
            {**domain.where, **domain.treatment, domain.over: value},
        )
        require_at(
            self.kind,
            case.case_id,
            "baseline",
            pair.reference,
            domain.metric,
            {**domain.where, **domain.baseline, domain.over: value},
        )
        mark = PairMark(
            value=value,
            case_id=case.case_id,
            outcome=pair_outcome(pair.subject, pair.reference, domain.comparator, domain.ratio),
            detail=comparison_detail(pair.subject, pair.reference, domain.comparator, domain.ratio),
        )
        return self.combine(self.empty(domain), ConsistencyState(marks=frozenset({mark})))

    def empty(self, domain: ConsistencyDomain) -> ConsistencyState:
        """No marks."""

        return ConsistencyState()

    def combine(self, left: ConsistencyState, right: ConsistencyState) -> ConsistencyState:
        """The union of the marks."""

        return ConsistencyState(marks=left.marks | right.marks)

    def decide(self, domain: ConsistencyDomain, state: ConsistencyState) -> Decided:
        """The threshold ladder over the distinct in-scope values."""

        outcomes = per_value(domain.in_scope, state.marks)
        verdict = threshold(outcomes, domain.min_pass)
        passes = values_with(outcomes, "pass")
        failing = values_with(outcomes, "fail")
        unsure = values_with(outcomes, "inconclusive")
        clause = "all" if domain.min_pass is None else str(domain.min_pass)
        match verdict:
            case "inconsistency":
                return Decided(
                    outcome=Violated(witnesses=failing_witnesses(state.marks)),
                    basis=verdict,
                    note=(
                        f"{len(passes)} of {len(outcomes)} in-scope values pass "
                        f"(min_pass={clause}); hard fails at {phrase(domain.over, failing)}"
                    ),
                )
            case "inconclusive":
                return Decided(
                    outcome=Inconclusive(),
                    basis=verdict,
                    note=(
                        f"{len(passes)} of {len(outcomes)} in-scope values pass "
                        f"(min_pass={clause}); within noise, approximate, or unobserved at "
                        f"{phrase(domain.over, unsure)}"
                    ),
                )
            case "holds":
                return Decided(
                    outcome=Holds(),
                    basis=verdict,
                    note=f"{len(passes)} of {len(outcomes)} in-scope values pass (min_pass={clause})",
                )
            case _:
                assert_never(verdict)

    def refine(self, domain: ConsistencyDomain, decided: Decided) -> Refinement | None:
        """The refined verdict the decision's basis names."""

        return refinement_of(decided.basis)


CONSISTENCY = ConsistencyRelation()
"""The installed `consistency` relation."""
