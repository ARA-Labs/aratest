"""`comparative`: the subject compares to the reference in scope, and widening is checked."""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar, Final, assert_never

from pydantic import BaseModel

from aratest.catalog.reported._cases import CellPair
from aratest.catalog.reported._domains import ComparativeDomain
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
    values_with,
    witnesses,
)
from aratest.catalog.reported._widen import (
    WidenClassification,
    classify_widen_text,
    widen_ground,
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

_FLIP_PRIORITY: Final[tuple[WidenClassification, ...]] = ("undeclared", "ambiguous", "declared")
"""Flip classifications in the order they decide a claim that holds in scope."""


class FlipMark(BaseModel, frozen=True, extra="forbid"):
    """A widened value where the relation hard-fails, classified against the claim's text."""

    value: str
    case_id: str
    classification: WidenClassification
    detail: str


class ComparativeState(BaseModel, frozen=True, extra="forbid"):
    """The marks of observed in-scope pairs and the flips of observed widened pairs.

    A widened pair that passes or is inconclusive leaves no mark: only a
    hard failure outside the declared scope is a flip.
    """

    marks: frozenset[PairMark] = frozenset()
    flips: frozenset[FlipMark] = frozenset()


def _flip_note(over: str, flips: Sequence[FlipMark], phrasing: str) -> str:
    return (
        f"the relation holds in scope, but widening flips it at "
        f"{phrase(over, (flip.value for flip in flips))}, {phrasing}"
    )


class ComparativeRelation(MonoidalRelation[ComparativeDomain, CellPair, ComparativeState]):
    """`subject <comparator> reference` at every `in_scope` value, with `widen` checked.

    Refined verdicts, first match wins: `scope_flip` (an in-scope failure,
    `Violated`); `inconclusive` (an in-scope pair within noise, approximate,
    or unobserved); `over_claim` (a widened failure the claim's text does not
    declare, `Violated`); `inconclusive` (an ambiguous flip);
    `documented_boundary` (every flip declared, `Holds`); else `holds`.
    """

    kind: ClassVar[str] = "comparative"
    version: ClassVar[str] = "1"
    domain_model: type[ComparativeDomain] = ComparativeDomain
    case_model: type[CellPair] = CellPair

    def resolve(self, domain: ComparativeDomain, measurements: MeasurementSet) -> PairResolution:
        """One pair per `in_scope` and per `widen` value."""

        slots = [
            Slot(
                positions={domain.over: value},
                subject_role="subject",
                subject_at={**domain.where, **domain.subject, domain.over: value},
                reference_role="reference",
                reference_at={**domain.where, **domain.reference, domain.over: value},
            )
            for value in (*domain.in_scope, *domain.widen)
        ]
        return resolve_slots(measurements, domain.metric, slots)

    def bind(
        self, claim_id: str, domain: ComparativeDomain, art: Artifact
    ) -> Binding[ComparativeDomain, CellPair]:
        """Resolve every pair and snapshot the claim's statement and conditions.

        Raise `MissingEvidence` naming each operand that does not resolve.
        """

        claim = art.claim(claim_id)
        measurements = reported_measurements(self.kind, art)
        resolution = self.resolve(domain, measurements)
        require_complete(resolution)
        return Binding[ComparativeDomain, CellPair](
            claim_id=claim_id,
            revision=art.revision,
            domain=domain,
            claim_statement=claim.statement,
            claim_conditions=claim.conditions,
            measurements=resolved_measurements(measurements, resolution.cases),
        )

    def observe(
        self, binding: Binding[ComparativeDomain, CellPair], case: Case[CellPair]
    ) -> ComparativeState:
        """Mark an in-scope pair; classify a widened pair that hard-fails as a flip.

        A flip is classified against the claim's conditions, or its statement
        when it states none.
        """

        domain = binding.domain
        pair = case.value
        value = position(self.kind, case.case_id, pair.subject, domain.over)
        if value not in domain.in_scope and value not in domain.widen:
            raise CaseOutsideDomain(
                self.kind, case.case_id, f"{domain.over}={value!r} is neither in scope nor widened"
            )
        require_at(
            self.kind,
            case.case_id,
            "subject",
            pair.subject,
            domain.metric,
            {**domain.where, **domain.subject, domain.over: value},
        )
        require_at(
            self.kind,
            case.case_id,
            "reference",
            pair.reference,
            domain.metric,
            {**domain.where, **domain.reference, domain.over: value},
        )
        outcome = pair_outcome(pair.subject, pair.reference, domain.comparator, domain.ratio)
        detail = comparison_detail(pair.subject, pair.reference, domain.comparator, domain.ratio)
        if value in domain.in_scope:
            observed = ComparativeState(
                marks=frozenset(
                    {PairMark(value=value, case_id=case.case_id, outcome=outcome, detail=detail)}
                )
            )
        elif outcome == "fail":
            ground = widen_ground(binding.claim_statement, binding.claim_conditions)
            flip = FlipMark(
                value=value,
                case_id=case.case_id,
                classification=classify_widen_text(ground, value),
                detail=detail,
            )
            observed = ComparativeState(flips=frozenset({flip}))
        else:
            observed = ComparativeState()
        return self.combine(self.empty(domain), observed)

    def empty(self, domain: ComparativeDomain) -> ComparativeState:
        """No marks and no flips."""

        return ComparativeState()

    def combine(self, left: ComparativeState, right: ComparativeState) -> ComparativeState:
        """The union of the marks and of the flips."""

        return ComparativeState(marks=left.marks | right.marks, flips=left.flips | right.flips)

    def decide(self, domain: ComparativeDomain, state: ComparativeState) -> Decided:
        """In-scope values decide; flips refine a claim that holds in scope."""

        outcomes = per_value(domain.in_scope, state.marks)
        failing = values_with(outcomes, "fail")
        if failing:
            return Decided(
                outcome=Violated(witnesses=failing_witnesses(state.marks)),
                basis="scope_flip",
                note=f"the relation fails inside the declared scope at {phrase(domain.over, failing)}",
            )
        unsure = values_with(outcomes, "inconclusive")
        if unsure:
            return Decided(
                outcome=Inconclusive(),
                basis="inconclusive",
                note=(
                    "in-scope comparison within noise, approximate, or unobserved at "
                    f"{phrase(domain.over, unsure)}"
                ),
            )
        flips = sorted(state.flips, key=lambda flip: (flip.value, flip.case_id))
        for classification in _FLIP_PRIORITY:
            picked = [flip for flip in flips if flip.classification == classification]
            if not picked:
                continue
            match classification:
                case "undeclared":
                    return Decided(
                        outcome=Violated(
                            witnesses=witnesses((flip.case_id, flip.detail) for flip in picked)
                        ),
                        basis="over_claim",
                        note=_flip_note(
                            domain.over, picked, "which the claim's text does not declare"
                        ),
                    )
                case "ambiguous":
                    return Decided(
                        outcome=Inconclusive(),
                        basis="inconclusive",
                        note=_flip_note(
                            domain.over, picked, "which is ambiguous against the claim's text"
                        ),
                    )
                case "declared":
                    return Decided(
                        outcome=Holds(),
                        basis="documented_boundary",
                        note=_flip_note(domain.over, picked, "which the claim's text declares"),
                    )
                case _:
                    assert_never(classification)
        return Decided(
            outcome=Holds(),
            basis="holds",
            note=f"the relation holds on all {len(outcomes)} in-scope values",
        )

    def refine(self, domain: ComparativeDomain, decided: Decided) -> Refinement | None:
        """The refined verdict the decision's basis names."""

        return refinement_of(decided.basis)


COMPARATIVE = ComparativeRelation()
"""The installed `comparative` relation."""
