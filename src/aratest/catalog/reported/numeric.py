"""Finite source-backed numeric reporting constraints, with complete-population folds."""

from __future__ import annotations

from typing import ClassVar

from aratest.catalog.reported._numeric_interval import evaluate
from aratest.catalog.reported._numeric_models import (
    NumericCase,
    NumericDomain,
    NumericInputsCase,
    NumericMark,
    NumericMember,
    NumericProblem,
    NumericResolution,
    NumericSelector,
    NumericState,
    NumericTerm,
    cell_key,
    input_key,
    selector_key,
    term_key,
)
from aratest.catalog.reported._pairing import CaseOutsideDomain, reported_measurements, require_at
from aratest.claims import (
    Artifact,
    Binding,
    Case,
    Decided,
    Holds,
    Inconclusive,
    Measurement,
    MeasurementSet,
    MissingEvidence,
    MonoidalRelation,
    Refinement,
    Violated,
    Witness,
)


def _resolved_key(term: NumericTerm, inputs: tuple[NumericInputsCase, ...]) -> str:
    return term_key(
        term.operation,
        term.reduction,
        [
            input_key(
                term.operation,
                cell_key(group.subject),
                None if group.reference is None else cell_key(group.reference),
            )
            for group in inputs
        ],
    )


def _duplicates(term: NumericTerm, inputs: tuple[NumericInputsCase, ...]) -> bool:
    keys: set[str] = set()
    for group in inputs:
        subject = cell_key(group.subject)
        reference = None if group.reference is None else cell_key(group.reference)
        if subject == reference:
            return True
        key = input_key(term.operation, subject, reference)
        if key in keys:
            return True
        keys.add(key)
    return False


class _Resolver:
    """A single-call selector cache; it never outlives the artifact resolution."""

    def __init__(self, measurements: MeasurementSet) -> None:
        self.measurements = measurements
        self.cache: dict[str, tuple[Measurement, ...]] = {}
        self.problems: list[NumericProblem] = []

    def select(self, selector: NumericSelector, member_id: str, role: str) -> Measurement | None:
        key = selector_key(selector)
        if key not in self.cache:
            self.cache[key] = self.measurements.select(selector.metric, selector.at)
        found = self.cache[key]
        if len(found) == 1:
            return found[0]
        self.problems.append(
            NumericProblem(
                reason="no_measurement" if not found else "ambiguous",
                member_id=member_id,
                role=role,
                detail=f"member {member_id!r} {role}: metric {selector.metric!r} at {selector.at} selected {len(found)} measurements",
            )
        )
        return None

    def term(
        self, term: NumericTerm, member_id: str, side: str
    ) -> tuple[NumericInputsCase, ...] | None:
        groups: list[NumericInputsCase] = []
        for index, operand in enumerate(term.operands):
            subject = self.select(operand.subject, member_id, f"{side}[{index}].subject")
            reference = (
                None
                if operand.reference is None
                else self.select(operand.reference, member_id, f"{side}[{index}].reference")
            )
            if subject is not None and (operand.reference is None or reference is not None):
                groups.append(NumericInputsCase(subject=subject, reference=reference))
        if len(groups) != len(term.operands):
            return None
        inputs = tuple(groups)
        if _duplicates(term, inputs):
            self.problems.append(
                NumericProblem(
                    reason="duplicate",
                    member_id=member_id,
                    role=side,
                    detail=f"member {member_id!r} {side} repeats a resolved input group or pairs a cell with itself",
                )
            )
            return None
        return inputs


class NumericConstraintRelation(MonoidalRelation[NumericDomain, NumericCase, NumericState]):
    """Check descriptive reporting consistency over an explicitly enumerated population."""

    kind: ClassVar[str] = "numeric_constraint"
    version: ClassVar[str] = "1"
    domain_model: type[NumericDomain] = NumericDomain
    case_model: type[NumericCase] = NumericCase

    def resolve(self, domain: NumericDomain, measurements: MeasurementSet) -> NumericResolution:
        resolver = _Resolver(measurements)
        cases: list[Case[NumericCase]] = []
        expressions: set[tuple[str, str | None]] = set()
        for member in domain.members:
            left = resolver.term(member.left, member.member_id, "left")
            right = (
                None
                if member.right is None
                else resolver.term(member.right, member.member_id, "right")
            )
            if left is None or (member.right is not None and right is None):
                continue
            key = (
                _resolved_key(member.left, left),
                None
                if member.right is None or right is None
                else _resolved_key(member.right, right),
            )
            if key in expressions:
                resolver.problems.append(
                    NumericProblem(
                        reason="duplicate",
                        member_id=member.member_id,
                        role="member",
                        detail=f"member {member.member_id!r} repeats a resolved member expression",
                    )
                )
                continue
            expressions.add(key)
            cases.append(
                Case[NumericCase](
                    case_id=member.member_id,
                    value=NumericCase(member_id=member.member_id, left=left, right=right),
                )
            )
        return NumericResolution(
            cases=tuple(cases), expected=len(domain.members), problems=tuple(resolver.problems)
        )

    def bind(
        self, claim_id: str, domain: NumericDomain, art: Artifact
    ) -> Binding[NumericDomain, NumericCase]:
        claim = art.claim(claim_id)
        measurements = reported_measurements(self.kind, art)
        resolution = self.resolve(domain, measurements)
        if resolution.problems:
            raise MissingEvidence("; ".join(problem.detail for problem in resolution.problems))
        used = {
            cell_key(cell)
            for case in resolution.cases
            for group in (*case.value.left, *(case.value.right or ()))
            for cell in (group.subject, group.reference)
            if cell is not None
        }
        snapshot: list[Measurement] = []
        for cell in measurements.measurements:
            key = cell_key(cell)
            if key in used:
                snapshot.append(cell)
                used.remove(key)
        return Binding[NumericDomain, NumericCase](
            claim_id=claim_id,
            revision=art.revision,
            domain=domain,
            claim_statement=claim.statement,
            claim_conditions=claim.conditions,
            measurements=tuple(snapshot),
        )

    def _validate_term(
        self, case_id: str, side: str, term: NumericTerm, groups: tuple[NumericInputsCase, ...]
    ) -> None:
        if len(groups) != len(term.operands):
            raise CaseOutsideDomain(
                self.kind,
                case_id,
                f"{side} has {len(groups)} input groups, expected {len(term.operands)}",
            )
        for index, (operand, group) in enumerate(zip(term.operands, groups, strict=True)):
            require_at(
                self.kind,
                case_id,
                f"{side}[{index}].subject",
                group.subject,
                operand.subject.metric,
                operand.subject.at,
            )
            if operand.reference is None:
                if group.reference is not None:
                    raise CaseOutsideDomain(
                        self.kind, case_id, f"{side}[{index}] has an undeclared reference"
                    )
            elif group.reference is None:
                raise CaseOutsideDomain(
                    self.kind, case_id, f"{side}[{index}] is missing its reference"
                )
            else:
                require_at(
                    self.kind,
                    case_id,
                    f"{side}[{index}].reference",
                    group.reference,
                    operand.reference.metric,
                    operand.reference.at,
                )
        if _duplicates(term, groups):
            raise CaseOutsideDomain(
                self.kind, case_id, f"{side} aliases a source cell or input group"
            )

    def observe(
        self, binding: Binding[NumericDomain, NumericCase], case: Case[NumericCase]
    ) -> NumericState:
        member: NumericMember | None = next(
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
        self._validate_term(case.case_id, "left", member.left, case.value.left)
        if member.right is None:
            if case.value.right is not None:
                raise CaseOutsideDomain(self.kind, case.case_id, "undeclared right term")
        elif case.value.right is None:
            raise CaseOutsideDomain(self.kind, case.case_id, "missing right term")
        else:
            self._validate_term(case.case_id, "right", member.right, case.value.right)
        outcome, detail = evaluate(binding.domain, member, case.value)
        expression = (
            _resolved_key(member.left, case.value.left),
            None
            if member.right is None or case.value.right is None
            else _resolved_key(member.right, case.value.right),
        )
        return NumericState(
            marks=frozenset(
                {
                    NumericMark(
                        member_id=member.member_id,
                        case_id=case.case_id,
                        expression=expression,
                        outcome=outcome,
                        detail=detail,
                    ),
                }
            )
        )

    def empty(self, domain: NumericDomain) -> NumericState:
        return NumericState()

    def combine(self, left: NumericState, right: NumericState) -> NumericState:
        return NumericState(marks=left.marks | right.marks)

    def decide(self, domain: NumericDomain, state: NumericState) -> Decided:
        by_member: dict[str, list[NumericMark]] = {}
        for mark in state.marks:
            by_member.setdefault(mark.member_id, []).append(mark)
        missing = sorted(
            member.member_id for member in domain.members if member.member_id not in by_member
        )
        if missing:
            return Decided(
                outcome=Inconclusive(),
                basis="inconclusive",
                note=f"unobserved declared members: {missing}",
            )
        expression_members: dict[tuple[str, str | None], set[str]] = {}
        for mark in state.marks:
            expression_members.setdefault(mark.expression, set()).add(mark.member_id)
        aliases = sorted(
            {
                member_id
                for members in expression_members.values()
                if len(members) > 1
                for member_id in members
            }
        )
        if aliases:
            return Decided(
                outcome=Inconclusive(),
                basis="inconclusive",
                note=f"aliased member expressions: {aliases}",
            )
        passes = 0
        uncertain: list[str] = []
        failures: list[tuple[str, str]] = []
        for member in domain.members:
            marks = by_member[member.member_id]
            outcomes = {mark.outcome for mark in marks}
            if outcomes == {"pass"}:
                passes += 1
            elif outcomes == {"fail"}:
                failures.append(min((mark.case_id, mark.detail) for mark in marks))
            else:
                uncertain.append(member.member_id)
        minimum = len(domain.members) if domain.min_pass is None else domain.min_pass
        note = f"{passes} of {len(domain.members)} members certainly pass (min_pass={minimum}); uncertain members: {sorted(uncertain)}"
        if passes >= minimum:
            return Decided(outcome=Holds(), basis="holds", note=note)
        if passes + len(uncertain) < minimum:
            chosen: dict[str, str] = {}
            for case_id, detail in sorted(failures):
                chosen.setdefault(case_id, detail)
            return Decided(
                outcome=Violated(
                    witnesses=tuple(
                        Witness(case_id=case_id, detail=detail)
                        for case_id, detail in chosen.items()
                    )
                ),
                basis="inconsistency",
                note=note,
            )
        return Decided(outcome=Inconclusive(), basis="inconclusive", note=note)

    def refine(self, domain: NumericDomain, decided: Decided) -> Refinement | None:
        return Refinement(label=decided.basis) if decided.basis else None


NUMERIC_CONSTRAINT: NumericConstraintRelation = NumericConstraintRelation()
