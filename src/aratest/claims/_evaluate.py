"""The one claim evaluator: boundary, gate, observe, fold, refine, and the record.

The evaluator reads a relation, a bound binding, the bound inputs, and a
case batch. It takes no artifact, generator, session, or path, so a check
never generates cases, starts a process, reads the artifact, or writes a
file. `check` reaches it through a bound claim, and replay through
a bound claim rebuilt from a saved record.
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel

from aratest.claims._binding import Binding
from aratest.claims._cases import (
    CaseBatch,
    CaseModelMismatch,
    CaseSchemaMismatch,
    Coverage,
    SavedCaseBatch,
)
from aratest.claims._outcomes import (
    Decided,
    NoVerdict,
    NoVerdictReason,
    Outcome,
    Refinement,
    Violated,
)
from aratest.claims._policy import StatusPolicy, feedback_for
from aratest.claims._record import BoundInputs, CheckRecord, PropertyCheck
from aratest.claims._registry import RelationContractError
from aratest.claims._relation import Relation
from aratest.claims._result import ClaimResult


def admit_batch(
    inputs: BoundInputs, case_model: type[BaseModel], batch: CaseBatch[Any]
) -> SavedCaseBatch:
    """The detached saved snapshot of `batch`, once it is admissible for `inputs`.

    Raise `CaseSchemaMismatch` when the batch's schema is not the bound
    case schema, and `CaseModelMismatch`, naming the case, when a case value's
    exact type is not `case_model`. The snapshot is taken before any relation
    code runs, so nothing a relation does can change the recorded input.
    """

    if batch.schema_ref != inputs.case_schema:
        raise CaseSchemaMismatch(case_model, inputs.case_schema, batch.schema_ref)
    for case in batch.cases:
        if type(case.value) is not case_model:
            raise CaseModelMismatch(case_model, type(case.value), case.case_id)
    return batch.saved()


def gate(coverage: Coverage) -> NoVerdict | None:
    """The framework's verdict on a batch's coverage, before any observation.

    An incomplete batch is `rejected_case` when the producer rejected cases
    and `incomplete_coverage` otherwise, even when the cases it holds would
    violate the claim. A complete batch with no cases is `no_cases`. Only a
    complete, nonempty batch passes the gate, which returns `None`.
    """

    if not coverage.complete:
        reason: NoVerdictReason = "rejected_case" if coverage.rejected else "incomplete_coverage"
        return NoVerdict(reason=reason, detail="; ".join(coverage.reasons))
    if coverage.obtained == 0:
        return NoVerdict(reason="no_cases")
    return None


def claim_result(
    inputs: BoundInputs,
    batch: SavedCaseBatch,
    policy: StatusPolicy,
    outcome: Outcome,
    *,
    note: str = "",
    refinement: Refinement | None = None,
    statistic: float | None = None,
) -> ClaimResult:
    """The result of one check, with its one-check record.

    The recommendation and feedback are computed from the outcome, so the
    result agrees with its record by construction.
    """

    record = CheckRecord(
        checks=(
            PropertyCheck(
                inputs=inputs,
                batch=batch,
                policy=policy,
                outcome=outcome,
                note=note,
                refinement=refinement,
                statistic=statistic,
            ),
        )
    )
    return ClaimResult(
        claim_id=inputs.declaration.claim_id,
        relation=inputs.relation,
        outcome=outcome,
        note=note,
        statistic=statistic,
        refinement=refinement,
        recommendation=policy.recommend(outcome),
        feedback=feedback_for(outcome, note, refinement),
        record=record,
    )


def _decided(relation: Relation[Any, Any, Any], decided: object, case_ids: set[str]) -> Decided:
    """`decided` when it is a valid fold result for a batch of `case_ids`."""

    name = type(relation).__qualname__
    if not isinstance(decided, Decided):
        raise RelationContractError(
            f"relation {name} (kind {relation.kind!r}) folded to "
            f"{type(decided).__qualname__}, not Decided"
        )
    if isinstance(decided.outcome, Violated):
        for witness in decided.outcome.witnesses:
            if witness.case_id not in case_ids:
                raise RelationContractError(
                    f"relation {name} (kind {relation.kind!r}) named witness "
                    f"{witness.case_id!r}, which is not a case of the batch"
                )
    if decided.statistic is not None and not math.isfinite(decided.statistic):
        raise RelationContractError(
            f"relation {name} (kind {relation.kind!r}) gave the non-finite statistic "
            f"{decided.statistic!r}"
        )
    return decided


def evaluate_bound(
    relation: Relation[Any, Any, Any],
    binding: Binding[Any, Any],
    inputs: BoundInputs,
    batch: CaseBatch[Any],
    policy: StatusPolicy,
) -> ClaimResult:
    """Check `batch` against a bound claim: the only claim evaluator.

    In order: admit the batch and save it (`admit_batch`); withhold a
    verdict when the gate fails, without observing anything; otherwise
    observe each case of the saved snapshot in batch order, fold the
    observations, and refine the decision. Relation code sees the snapshot's
    cases, not the caller's, which is also what replay sees. Exceptions
    raised by `observe`, `fold`, or `refine` propagate unchanged.
    """

    saved = admit_batch(inputs, relation.case_model, batch)
    withheld = gate(saved.coverage)
    if withheld is not None:
        return claim_result(inputs, saved, policy, withheld)

    cases = saved.typed(relation.case_model).cases
    observations = tuple(relation.observe(binding, case) for case in cases)
    return decided_result(
        relation, binding, inputs, saved, policy, relation.fold(binding.domain, observations)
    )


def decided_result(
    relation: Relation[Any, Any, Any],
    binding: Binding[Any, Any],
    inputs: BoundInputs,
    saved: SavedCaseBatch,
    policy: StatusPolicy,
    folded: object,
) -> ClaimResult:
    """The result of a batch that passed the gate, from what the relation `folded` it to.

    `folded` must be a valid `Decided` for the cases of `saved`; the decision
    is then refined and recorded with `saved` as the batch. `evaluate_bound`
    and `Accumulator` both end here, so their results cannot differ in how a
    decision becomes a result.
    """

    decided = _decided(relation, folded, {case.case_id for case in saved.cases})
    refinement = relation.refine(binding.domain, decided)
    if refinement is not None and not isinstance(refinement, Refinement):
        raise RelationContractError(
            f"relation {type(relation).__qualname__} (kind {relation.kind!r}) refined to "
            f"{type(refinement).__qualname__}, not a Refinement or None"
        )
    return claim_result(
        inputs,
        saved,
        policy,
        decided.outcome,
        note=decided.note,
        refinement=refinement,
        statistic=decided.statistic,
    )
