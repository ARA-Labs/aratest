"""`compound_consistency`: per group, a consistency scan and a one-sided ID check."""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from pydantic import BaseModel

from aratest.catalog.reported._cases import CellPair
from aratest.catalog.reported._domains import CompoundConsistencyDomain
from aratest.catalog.reported._gate import (
    PairOutcome,
    comparison_detail,
    id_detail,
    id_outcome,
    pair_outcome,
)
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
    ThresholdVerdict,
    failing_witnesses,
    per_value,
    phrase,
    refinement_of,
    threshold,
    witnesses,
    worst,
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


class IdMark(BaseModel, frozen=True, extra="forbid"):
    """One observed ID pair: its case, outcome, and compared values."""

    case_id: str
    outcome: PairOutcome
    detail: str


class GroupMarks(BaseModel, frozen=True, extra="forbid"):
    """One group's in-scope marks and ID marks."""

    ood: frozenset[PairMark] = frozenset()
    id: frozenset[IdMark] = frozenset()


class CompoundState(BaseModel, frozen=True, extra="forbid"):
    """Marks per declared group; every state for a domain holds every declared group."""

    groups: dict[str, GroupMarks]


class CompoundConsistencyRelation(
    MonoidalRelation[CompoundConsistencyDomain, CellPair, CompoundState]
):
    """Per group: `consistency` over `in_scope`, and the treatment not degraded at `id_value`.

    Refined verdicts, first match wins: `inconsistency` (a group's scan
    fails, `Violated`); `inconclusive` (a group's scan cannot be asserted);
    `weakened` (every scan holds but an ID cell degrades beyond
    `id_tolerance`, `Violated`); `inconclusive` (an ID cell is approximate,
    unobserved, or too close to the tolerance for its printed digits); else `holds`.
    """

    kind: ClassVar[str] = "compound_consistency"
    version: ClassVar[str] = "2"
    domain_model: type[CompoundConsistencyDomain] = CompoundConsistencyDomain
    case_model: type[CellPair] = CellPair

    def resolve(
        self, domain: CompoundConsistencyDomain, measurements: MeasurementSet
    ) -> PairResolution:
        """One pair per group and per value of `in_scope` plus `id_value`."""

        slots = [
            Slot(
                positions={domain.group: group, domain.over: value},
                subject_role="treatment",
                subject_at={
                    **domain.where,
                    **domain.treatment,
                    domain.group: group,
                    domain.over: value,
                },
                reference_role="baseline",
                reference_at={
                    **domain.where,
                    **domain.baseline,
                    domain.group: group,
                    domain.over: value,
                },
            )
            for group in domain.groups
            for value in (*domain.in_scope, domain.id_value)
        ]
        return resolve_slots(measurements, domain.metric, slots)

    def bind(
        self, claim_id: str, domain: CompoundConsistencyDomain, art: Artifact
    ) -> Binding[CompoundConsistencyDomain, CellPair]:
        """Resolve every pair; raise `MissingEvidence` naming each operand that does not resolve."""

        claim = art.claim(claim_id)
        measurements = reported_measurements(self.kind, art)
        resolution = self.resolve(domain, measurements)
        require_complete(resolution)
        return Binding[CompoundConsistencyDomain, CellPair](
            claim_id=claim_id,
            revision=art.revision,
            domain=domain,
            claim_statement=claim.statement,
            claim_conditions=claim.conditions,
            measurements=resolved_measurements(measurements, resolution.cases),
        )

    def observe(
        self, binding: Binding[CompoundConsistencyDomain, CellPair], case: Case[CellPair]
    ) -> CompoundState:
        """Mark the pair in its group: an ID mark at `id_value`, else an in-scope mark."""

        domain = binding.domain
        pair = case.value
        group = position(self.kind, case.case_id, pair.subject, domain.group)
        value = position(self.kind, case.case_id, pair.subject, domain.over)
        if group not in domain.groups:
            raise CaseOutsideDomain(
                self.kind, case.case_id, f"{domain.group}={group!r} is not declared"
            )
        if value != domain.id_value and value not in domain.in_scope:
            raise CaseOutsideDomain(
                self.kind,
                case.case_id,
                f"{domain.over}={value!r} is neither in scope nor the ID value",
            )
        cell = {domain.group: group, domain.over: value}
        require_at(
            self.kind,
            case.case_id,
            "treatment",
            pair.subject,
            domain.metric,
            {**domain.where, **domain.treatment, **cell},
        )
        require_at(
            self.kind,
            case.case_id,
            "baseline",
            pair.reference,
            domain.metric,
            {**domain.where, **domain.baseline, **cell},
        )
        if value == domain.id_value:
            marks = GroupMarks(
                id=frozenset(
                    {
                        IdMark(
                            case_id=case.case_id,
                            outcome=id_outcome(
                                pair.subject,
                                pair.reference,
                                domain.id_comparator,
                                domain.id_tolerance,
                            ),
                            detail=id_detail(
                                pair.subject,
                                pair.reference,
                                domain.id_comparator,
                                domain.id_tolerance,
                            ),
                        )
                    }
                )
            )
        else:
            marks = GroupMarks(
                ood=frozenset(
                    {
                        PairMark(
                            value=value,
                            case_id=case.case_id,
                            outcome=pair_outcome(
                                pair.subject, pair.reference, domain.comparator, None
                            ),
                            detail=comparison_detail(
                                pair.subject, pair.reference, domain.comparator, None
                            ),
                        )
                    }
                )
            )
        return self.combine(self.empty(domain), CompoundState(groups={group: marks}))

    def empty(self, domain: CompoundConsistencyDomain) -> CompoundState:
        """Every declared group, with no marks."""

        return CompoundState(groups={group: GroupMarks() for group in domain.groups})

    def combine(self, left: CompoundState, right: CompoundState) -> CompoundState:
        """The per-group union of the marks."""

        groups: dict[str, GroupMarks] = {}
        for group in sorted({*left.groups, *right.groups}):
            first = left.groups.get(group, GroupMarks())
            second = right.groups.get(group, GroupMarks())
            groups[group] = GroupMarks(ood=first.ood | second.ood, id=first.id | second.id)
        return CompoundState(groups=groups)

    def decide(self, domain: CompoundConsistencyDomain, state: CompoundState) -> Decided:
        """The scan ladder per group, then the ID checks, across groups."""

        scans: dict[str, ThresholdVerdict] = {}
        ids: dict[str, PairOutcome] = {}
        for group in domain.groups:
            marks = state.groups.get(group, GroupMarks())
            scans[group] = threshold(per_value(domain.in_scope, marks.ood), domain.min_pass)
            ids[group] = worst(mark.outcome for mark in marks.id) or "inconclusive"

        def picked(found: Mapping[str, str], target: str) -> list[str]:
            return sorted(group for group, outcome in found.items() if outcome == target)

        failing = picked(scans, "inconsistency")
        if failing:
            return Decided(
                outcome=Violated(
                    witnesses=failing_witnesses(
                        mark for group in failing for mark in state.groups[group].ood
                    )
                ),
                basis="inconsistency",
                note=f"the in-scope relation fails for {phrase(domain.group, failing)}",
            )
        unsure = picked(scans, "inconclusive")
        if unsure:
            return Decided(
                outcome=Inconclusive(),
                basis="inconclusive",
                note=f"the in-scope relation cannot be asserted for {phrase(domain.group, unsure)}",
            )
        degraded = picked(ids, "fail")
        if degraded:
            return Decided(
                outcome=Violated(
                    witnesses=witnesses(
                        (mark.case_id, mark.detail)
                        for group in degraded
                        for mark in state.groups[group].id
                        if mark.outcome == "fail"
                    )
                ),
                basis="weakened",
                note=(
                    f"every group holds in scope, but {domain.over}={domain.id_value} degrades "
                    f"beyond id_tolerance={domain.id_tolerance!r} for {phrase(domain.group, degraded)}"
                ),
            )
        unsure_ids = picked(ids, "inconclusive")
        if unsure_ids:
            return Decided(
                outcome=Inconclusive(),
                basis="inconclusive",
                note=(
                    f"every group holds in scope, but {domain.over}={domain.id_value} is approximate, "
                    f"unobserved, or too close to call for {phrase(domain.group, unsure_ids)}"
                ),
            )
        return Decided(
            outcome=Holds(),
            basis="holds",
            note=(
                f"all {len(domain.groups)} groups hold in scope and at "
                f"{domain.over}={domain.id_value} within id_tolerance={domain.id_tolerance!r}"
            ),
        )

    def refine(self, domain: CompoundConsistencyDomain, decided: Decided) -> Refinement | None:
        """The refined verdict the decision's basis names."""

        return refinement_of(decided.basis)


COMPOUND_CONSISTENCY = CompoundConsistencyRelation()
"""The installed `compound_consistency` relation."""
