"""Exact descriptive predicates over a complete, distinct reported-count population."""

from __future__ import annotations

import json
from typing import ClassVar

from aratest.catalog.reported._count_models import (
    CountSourceIdentity,
    ReportedCountCase,
    ReportedCountDomain,
    ReportedCountMark,
    ReportedCountPredicate,
    ReportedCountProblem,
    ReportedCountResolution,
    ReportedCountState,
    ReportedCountTrace,
    source_identity,
)
from aratest.catalog.reported._pairing import CaseOutsideDomain, reported_measurements
from aratest.claims import (
    Artifact,
    Binding,
    Case,
    Decided,
    Holds,
    Inconclusive,
    MeasurementSet,
    MissingEvidence,
    MonoidalRelation,
    Refinement,
    Violated,
    Witness,
)


def _passes(numerator: int, predicate: ReportedCountPredicate) -> bool:
    match predicate.comparator:
        case "eq":
            return numerator == predicate.target
        case "lt":
            return numerator < predicate.target
        case "le":
            return numerator <= predicate.target
        case "gt":
            return numerator > predicate.target
        case "ge":
            return numerator >= predicate.target


class ReportedCountRelation(
    MonoidalRelation[ReportedCountDomain, ReportedCountCase, ReportedCountState]
):
    """Check reported integer counts, not population risk or scalar precision."""

    kind: ClassVar[str] = "reported_count"
    version: ClassVar[str] = "1"
    domain_model: type[ReportedCountDomain] = ReportedCountDomain
    case_model: type[ReportedCountCase] = ReportedCountCase

    def resolve(
        self, domain: ReportedCountDomain, measurements: MeasurementSet
    ) -> ReportedCountResolution:
        cases: list[Case[ReportedCountCase]] = []
        problems: list[ReportedCountProblem] = []
        used: set[CountSourceIdentity] = set()
        for member in domain.members:
            found = measurements.select_counts(member.selector.metric, member.selector.at)
            if len(found) != 1:
                problems.append(
                    ReportedCountProblem(
                        reason="no_count" if not found else "ambiguous",
                        member_id=member.member_id,
                        detail=f"member {member.member_id!r}: metric {member.selector.metric!r} at {member.selector.at} selected {len(found)} counts",
                    )
                )
                continue
            count = found[0]
            if count.denominator != member.denominator:
                problems.append(
                    ReportedCountProblem(
                        reason="denominator_mismatch",
                        member_id=member.member_id,
                        detail=f"member {member.member_id!r}: observed denominator {count.denominator}, required {member.denominator}",
                    )
                )
                continue
            identity = source_identity(count)
            if identity in used:
                problems.append(
                    ReportedCountProblem(
                        reason="duplicate",
                        member_id=member.member_id,
                        detail=f"member {member.member_id!r} repeats source cell {identity}",
                    )
                )
                continue
            used.add(identity)
            cases.append(
                Case[ReportedCountCase](
                    case_id=member.member_id,
                    value=ReportedCountCase(member_id=member.member_id, count=count),
                )
            )
        return ReportedCountResolution(
            cases=tuple(cases), expected=len(domain.members), problems=tuple(problems)
        )

    def bind(
        self, claim_id: str, domain: ReportedCountDomain, art: Artifact
    ) -> Binding[ReportedCountDomain, ReportedCountCase]:
        claim = art.claim(claim_id)
        resolution = self.resolve(domain, reported_measurements(self.kind, art))
        if resolution.problems:
            raise MissingEvidence("; ".join(problem.detail for problem in resolution.problems))
        return Binding[ReportedCountDomain, ReportedCountCase](
            claim_id=claim_id,
            revision=art.revision,
            domain=domain,
            claim_statement=claim.statement,
            claim_conditions=claim.conditions,
            counts=tuple(case.value.count for case in resolution.cases),
        )

    def observe(
        self,
        binding: Binding[ReportedCountDomain, ReportedCountCase],
        case: Case[ReportedCountCase],
    ) -> ReportedCountState:
        member = next(
            (
                member
                for member in binding.domain.members
                if member.member_id == case.value.member_id
            ),
            None,
        )
        if member is None:
            raise CaseOutsideDomain(
                self.kind, case.case_id, f"undeclared member {case.value.member_id!r}"
            )
        count = case.value.count
        selected = MeasurementSet(counts=binding.counts).select_counts(
            member.selector.metric, member.selector.at
        )
        if len(selected) != 1 or count != selected[0]:
            raise CaseOutsideDomain(
                self.kind, case.case_id, "count does not match the member's exact bound source"
            )
        if count.denominator != member.denominator:
            raise CaseOutsideDomain(
                self.kind, case.case_id, "count denominator differs from the declared trial count"
            )
        passed = _passes(count.numerator, binding.domain.predicate)
        trace = ReportedCountTrace(
            member_id=member.member_id,
            count=count,
            required_denominator=member.denominator,
            predicate=binding.domain.predicate,
            passed=passed,
        )
        return ReportedCountState(
            marks=frozenset(
                {
                    ReportedCountMark(
                        member_id=member.member_id,
                        case_id=case.case_id,
                        source_identity=source_identity(count),
                        passed=passed,
                        detail=json.dumps(
                            trace.model_dump(mode="json"), ensure_ascii=False, sort_keys=True
                        ),
                    )
                }
            )
        )

    def empty(self, domain: ReportedCountDomain) -> ReportedCountState:
        return ReportedCountState()

    def combine(self, left: ReportedCountState, right: ReportedCountState) -> ReportedCountState:
        return ReportedCountState(marks=left.marks | right.marks)

    def decide(self, domain: ReportedCountDomain, state: ReportedCountState) -> Decided:
        by_member: dict[str, list[ReportedCountMark]] = {}
        by_source: dict[CountSourceIdentity, set[str]] = {}
        for mark in state.marks:
            by_member.setdefault(mark.member_id, []).append(mark)
            by_source.setdefault(mark.source_identity, set()).add(mark.member_id)
        declared = {member.member_id for member in domain.members}
        missing = sorted(declared - by_member.keys())
        unknown = sorted(by_member.keys() - declared)
        if missing or unknown:
            return Decided(
                outcome=Inconclusive(),
                basis="inconclusive",
                note=f"unobserved declared members: {missing}; undeclared observed members: {unknown}",
            )
        aliases = sorted(
            {
                member_id
                for members in by_source.values()
                if len(members) > 1
                for member_id in members
            }
        )
        conflicts = sorted(
            member_id
            for member_id, marks in by_member.items()
            if len({mark.detail for mark in marks}) != 1
        )
        if aliases or conflicts:
            return Decided(
                outcome=Inconclusive(),
                basis="inconclusive",
                note=f"aliased source members: {aliases}; conflicting members: {conflicts}",
            )
        failures = [(mark.case_id, mark.detail) for mark in state.marks if not mark.passed]
        if failures:
            case_id, detail = min(failures)
            return Decided(
                outcome=Violated(witnesses=(Witness(case_id=case_id, detail=detail),)),
                basis="inconsistency",
                note=f"all {len(domain.members)} members observed; an exact numerator predicate failed",
            )
        return Decided(
            outcome=Holds(),
            basis="holds",
            note=f"all {len(domain.members)} distinct members satisfy the exact numerator predicate",
        )

    def refine(self, domain: ReportedCountDomain, decided: Decided) -> Refinement | None:
        return Refinement(label=decided.basis) if decided.basis else None


REPORTED_COUNT: ReportedCountRelation = ReportedCountRelation()
