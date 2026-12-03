"""`best_baseline_consistency`: the treatment beats every baseline the measurements report."""

from __future__ import annotations

from collections.abc import Iterable
from typing import ClassVar

from pydantic import BaseModel, FiniteFloat

from aratest.catalog.reported._cases import CellPair
from aratest.catalog.reported._domains import BestBaselineConsistencyDomain
from aratest.catalog.reported._gate import PairOutcome, comparison_detail, pair_outcome
from aratest.catalog.reported._pairing import (
    CaseOutsideDomain,
    OperandProblem,
    PairResolution,
    Slot,
    cohort_pins,
    expected_cohort,
    position,
    reported_measurements,
    require_at,
    require_complete,
    resolve_slots,
    resolved_measurements,
)
from aratest.catalog.reported._tally import (
    ThresholdVerdict,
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


class BaselineMark(BaseModel, frozen=True, extra="forbid"):
    """One observed treatment-versus-baseline pair at one cell."""

    baseline: str
    case_id: str
    outcome: PairOutcome
    reference_value: FiniteFloat
    detail: str


class BestGroupMarks(BaseModel, frozen=True, extra="forbid"):
    """One group's marks per effective in-scope cell."""

    cells: dict[str, frozenset[BaselineMark]]


class BestBaselineState(BaseModel, frozen=True, extra="forbid"):
    """The expected cohort and every declared group's marks.

    The identity has an empty cohort; every observation carries the full
    cohort its binding expects, so a cell passes only once every expected
    baseline is marked. The implicit group of a domain without `group` is
    `None`.
    """

    cohort: frozenset[str] = frozenset()
    groups: dict[str | None, BestGroupMarks]


def _cell_outcome(
    cohort: frozenset[str], marks: Iterable[BaselineMark], higher_is_better: bool
) -> tuple[PairOutcome, BaselineMark | None]:
    """One cell's outcome and, when it fails, its deciding baseline mark.

    The per-pair rounding rule applies to every baseline. Any failing baseline fails
    the cell; the deciding one has the extreme reference value, then the
    smallest baseline name. Otherwise any inconclusive or unmarked baseline,
    or an empty cohort, makes the cell inconclusive.
    """

    if not cohort:
        return "inconclusive", None
    in_cohort = [mark for mark in marks if mark.baseline in cohort]
    failing = [mark for mark in in_cohort if mark.outcome == "fail"]
    if failing:
        return "fail", min(
            failing,
            key=lambda mark: (
                -mark.reference_value if higher_is_better else mark.reference_value,
                mark.baseline,
                mark.case_id,
            ),
        )
    by_baseline = {
        baseline: worst(mark.outcome for mark in in_cohort if mark.baseline == baseline)
        for baseline in cohort
    }
    if any(outcome != "pass" for outcome in by_baseline.values()):
        return "inconclusive", None
    return "pass", None


def _group_label(group: str | None) -> str:
    return "(all)" if group is None else group


class BestBaselineConsistencyRelation(
    MonoidalRelation[BestBaselineConsistencyDomain, CellPair, BestBaselineState]
):
    """The treatment beats every cohort baseline at each in-scope cell of every group.

    Per group, the `consistency` ladder runs over the cells with the group's
    effective `in_scope` and `min_pass`. Refined verdicts across groups:
    `inconsistency` (a group fails, `Violated`, witnessed by each failing
    cell's deciding baseline pair); `inconclusive`; else `holds`.
    """

    kind: ClassVar[str] = "best_baseline_consistency"
    version: ClassVar[str] = "2"
    domain_model: type[BestBaselineConsistencyDomain] = BestBaselineConsistencyDomain
    case_model: type[CellPair] = CellPair

    def resolve(
        self, domain: BestBaselineConsistencyDomain, measurements: MeasurementSet
    ) -> PairResolution:
        """One pair per group, effective in-scope value, and cohort baseline.

        An empty cohort is a `cohort` problem: there is nothing to beat, so
        it is missing evidence rather than a vacuous pass.
        """

        cohort = expected_cohort(domain, measurements.measurements)
        if not cohort:
            problem = OperandProblem(
                reason="no_measurement",
                role="cohort",
                metric=domain.metric,
                at=cohort_pins(domain),
                found=0,
            )
            return resolve_slots(measurements, domain.metric, (), (problem,))
        slots: list[Slot] = []
        for group in domain.group_keys():
            in_scope, _ = domain.clause(group)
            pins = {} if group is None or domain.group is None else {domain.group: group}
            for value in in_scope:
                cell = {**pins, domain.over: value}
                for baseline in cohort:
                    slots.append(
                        Slot(
                            positions={**cell, domain.baseline_axis: baseline},
                            subject_role="treatment",
                            subject_at={**domain.where, **domain.treatment, **cell},
                            reference_role="baseline",
                            reference_at={
                                **domain.where,
                                **domain.treatment,
                                domain.baseline_axis: baseline,
                                **cell,
                            },
                        )
                    )
        return resolve_slots(measurements, domain.metric, slots)

    def bind(
        self, claim_id: str, domain: BestBaselineConsistencyDomain, art: Artifact
    ) -> Binding[BestBaselineConsistencyDomain, CellPair]:
        """Resolve every pair; raise `MissingEvidence` naming each operand that does not resolve.

        The binding's measurements include every cohort baseline, so
        `observe` derives the same cohort from them.
        """

        claim = art.claim(claim_id)
        measurements = reported_measurements(self.kind, art)
        resolution = self.resolve(domain, measurements)
        require_complete(resolution)
        return Binding[BestBaselineConsistencyDomain, CellPair](
            claim_id=claim_id,
            revision=art.revision,
            domain=domain,
            claim_statement=claim.statement,
            claim_conditions=claim.conditions,
            measurements=resolved_measurements(measurements, resolution.cases),
        )

    def observe(
        self, binding: Binding[BestBaselineConsistencyDomain, CellPair], case: Case[CellPair]
    ) -> BestBaselineState:
        """Mark the treatment-versus-baseline pair at its cell, with the binding's full cohort."""

        domain = binding.domain
        pair = case.value
        group = (
            None
            if domain.group is None
            else position(self.kind, case.case_id, pair.subject, domain.group)
        )
        if domain.group is not None and group not in domain.groups:
            raise CaseOutsideDomain(
                self.kind, case.case_id, f"{domain.group}={group!r} is not declared"
            )
        value = position(self.kind, case.case_id, pair.subject, domain.over)
        in_scope, _ = domain.clause(group)
        if value not in in_scope:
            raise CaseOutsideDomain(
                self.kind, case.case_id, f"{domain.over}={value!r} is not in the group's scope"
            )
        cohort = expected_cohort(domain, binding.measurements)
        baseline = pair.reference.at.get(domain.baseline_axis)
        if baseline is None or baseline not in cohort:
            raise CaseOutsideDomain(
                self.kind,
                case.case_id,
                f"{domain.baseline_axis}={baseline!r} is not a cohort baseline",
            )
        cell = {domain.over: value}
        if domain.group is not None and group is not None:
            cell[domain.group] = group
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
            {**domain.where, **domain.treatment, domain.baseline_axis: baseline, **cell},
        )
        mark = BaselineMark(
            baseline=baseline,
            case_id=case.case_id,
            outcome=pair_outcome(pair.subject, pair.reference, domain.comparator, domain.ratio),
            reference_value=pair.reference.value,
            detail=comparison_detail(pair.subject, pair.reference, domain.comparator, domain.ratio),
        )
        observed = BestBaselineState(
            cohort=frozenset(cohort),
            groups={group: BestGroupMarks(cells={value: frozenset({mark})})},
        )
        return self.combine(self.empty(domain), observed)

    def empty(self, domain: BestBaselineConsistencyDomain) -> BestBaselineState:
        """Every declared group with its effective in-scope cells, no marks, and no cohort."""

        return BestBaselineState(
            groups={
                group: BestGroupMarks(
                    cells={value: frozenset() for value in domain.clause(group)[0]}
                )
                for group in domain.group_keys()
            }
        )

    def combine(self, left: BestBaselineState, right: BestBaselineState) -> BestBaselineState:
        """The union of the cohorts and the per-group, per-cell union of the marks."""

        groups: dict[str | None, BestGroupMarks] = {}
        for group in {**left.groups, **right.groups}:
            first = left.groups.get(group, BestGroupMarks(cells={}))
            second = right.groups.get(group, BestGroupMarks(cells={}))
            groups[group] = BestGroupMarks(
                cells={
                    value: first.cells.get(value, frozenset())
                    | second.cells.get(value, frozenset())
                    for value in {**first.cells, **second.cells}
                }
            )
        return BestBaselineState(cohort=left.cohort | right.cohort, groups=groups)

    def decide(self, domain: BestBaselineConsistencyDomain, state: BestBaselineState) -> Decided:
        """Each cell against every baseline, the ladder per group, then across groups."""

        higher_is_better = domain.comparator in ("gt", "ge", "ratio_ge")
        verdicts: dict[str | None, ThresholdVerdict] = {}
        deciding: dict[str | None, list[BaselineMark]] = {}
        for group in domain.group_keys():
            in_scope, min_pass = domain.clause(group)
            cells = state.groups.get(group, BestGroupMarks(cells={})).cells
            outcomes: dict[str, PairOutcome] = {}
            deciding[group] = []
            for value in in_scope:
                outcome, mark = _cell_outcome(
                    state.cohort, cells.get(value, frozenset()), higher_is_better
                )
                outcomes[value] = outcome
                if mark is not None:
                    deciding[group].append(mark)
            verdicts[group] = threshold(outcomes, min_pass)

        def picked(target: ThresholdVerdict) -> list[str | None]:
            return [group for group in domain.group_keys() if verdicts[group] == target]

        failing = picked("inconsistency")
        unsure = picked("inconclusive")
        axis = domain.group if domain.group is not None else "group"
        cohort = ", ".join(sorted(state.cohort))
        if failing:
            beaten_by = sorted({mark.baseline for group in failing for mark in deciding[group]})
            return Decided(
                outcome=Violated(
                    witnesses=witnesses(
                        (mark.case_id, mark.detail) for group in failing for mark in deciding[group]
                    )
                ),
                basis="inconsistency",
                note=(
                    f"a baseline in [{', '.join(beaten_by)}] beats the treatment for "
                    f"{phrase(axis, map(_group_label, failing))}"
                ),
            )
        if unsure:
            return Decided(
                outcome=Inconclusive(),
                basis="inconclusive",
                note=(
                    "the treatment ties, reads approximate, or is unobserved against a baseline "
                    f"of [{cohort}] for {phrase(axis, map(_group_label, unsure))}"
                ),
            )
        return Decided(
            outcome=Holds(),
            basis="holds",
            note=(
                f"the treatment is the best of {len(state.cohort)} baselines [{cohort}] "
                f"across all {len(verdicts)} groups"
            ),
        )

    def refine(self, domain: BestBaselineConsistencyDomain, decided: Decided) -> Refinement | None:
        """The refined verdict the decision's basis names."""

        return refinement_of(decided.basis)


BEST_BASELINE_CONSISTENCY = BestBaselineConsistencyRelation()
"""The installed `best_baseline_consistency` relation."""
