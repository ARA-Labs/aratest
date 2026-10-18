"""The evaluator's framework rules: batch admission, the coverage gate, and its record.

The gate and admission are the evaluator's own steps, run before any
relation code, so they are checked here with inline batches. Observation,
folding, refinement, and the recheck of a saved batch are exercised with the
catalog relations' own tests; no stand-in relation is used here.
"""

from __future__ import annotations

from typing import ClassVar

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st
from pydantic import BaseModel

from aratest.claims import (
    Accumulator,
    BoundClaim,
    BoundInputs,
    Case,
    CaseBatch,
    CaseModelMismatch,
    CaseSchemaMismatch,
    ClaimResult,
    Coverage,
    Declaration,
    NoVerdict,
    RelationIdentity,
    SavedBinding,
    SchemaRef,
    StatusPolicy,
    check,
)
from aratest.claims._evaluate import admit_batch, claim_result, gate


class _Run(BaseModel, frozen=True, extra="forbid"):
    """An inline case model: one run's metric values."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.run", version="1")

    values: tuple[float, ...]


class _TaggedRun(_Run, frozen=True):
    """A subclass of the case model with a field `_Run` would drop on save."""

    tag: str = "extra"


_INPUTS = BoundInputs(
    declaration=Declaration(claim_id="C1", kind="threshold", domain={"threshold": 0.85}),
    relation=RelationIdentity(kind="threshold", version="1"),
    binding=SavedBinding(claim_id="C1", revision="r1", domain={"threshold": 0.85}),
    case_schema=_Run.case_schema,
)
_FINITE = st.floats(allow_nan=False, allow_infinity=False)
_REASONS = st.lists(st.text(min_size=1, max_size=8).filter(str.strip), min_size=1, max_size=3)


@st.composite
def _batches(draw: st.DrawFn) -> CaseBatch[_Run]:
    """A batch of distinct cases with any coverage consistent with its size."""

    values = draw(st.lists(st.tuples(_FINITE), max_size=4))
    cases = tuple(
        Case[_Run](case_id=f"seed-{index}", value=_Run(values=value))
        for index, value in enumerate(values)
    )
    if draw(st.booleans()):
        coverage = Coverage(expected=len(cases), obtained=len(cases), complete=True)
    else:
        coverage = Coverage(
            expected=len(cases) + draw(st.integers(min_value=0, max_value=3)),
            obtained=len(cases),
            rejected=draw(st.integers(min_value=0, max_value=3)),
            complete=False,
            reasons=tuple(draw(_REASONS)),
        )
    return CaseBatch[_Run](schema_ref=_Run.case_schema, cases=cases, coverage=coverage)


@given(batch=_batches())
def test_only_a_complete_nonempty_batch_passes_the_gate(batch: CaseBatch[_Run]) -> None:
    coverage = batch.coverage
    withheld = gate(coverage)

    if not coverage.complete:
        expected = (
            ("rejected_case", "generation")
            if coverage.rejected
            else ("incomplete_coverage", "check")
        )
        assert isinstance(withheld, NoVerdict)
        assert (withheld.reason, withheld.stage) == expected
    elif not batch.cases:
        assert withheld == NoVerdict(reason="no_cases")
    else:
        assert withheld is None


@given(
    batch=_batches(),
    policy=st.sampled_from([StatusPolicy.DEFAULT, StatusPolicy(on_violated="refute")]),
)
def test_a_withheld_result_records_the_whole_batch(
    batch: CaseBatch[_Run], policy: StatusPolicy
) -> None:
    withheld = gate(batch.coverage)
    assume(withheld is not None)
    assert withheld is not None
    result = claim_result(_INPUTS, admit_batch(_INPUTS, _Run, batch), policy, withheld)

    assert not result.passed
    assert not result.property_failed
    assert (result.refinement, result.statistic) == (None, None)
    assert result.recommendation == policy.recommend(withheld)
    recorded = result.record.checks[0]
    assert recorded.batch.typed(_Run) == batch
    assert ClaimResult.model_validate_json(result.model_dump_json()) == result


def test_a_batch_of_another_schema_is_refused() -> None:
    other = SchemaRef(id="tests.run", version="2")
    batch = CaseBatch[_Run](
        schema_ref=other,
        cases=(),
        coverage=Coverage(expected=0, obtained=0, complete=True),
    )

    with pytest.raises(CaseSchemaMismatch):
        admit_batch(_INPUTS, _Run, batch)


def test_a_case_of_a_subclass_of_the_case_model_is_refused() -> None:
    batch = CaseBatch[_Run](
        schema_ref=_Run.case_schema,
        cases=(
            Case[_Run](case_id="seed-1", value=_Run(values=(0.9,))),
            Case[_Run](case_id="seed-2", value=_TaggedRun(values=(0.9,))),
        ),
        coverage=Coverage(expected=2, obtained=2, complete=True),
    )

    with pytest.raises(CaseModelMismatch) as raised:
        admit_batch(_INPUTS, _Run, batch)

    assert raised.value.case_id == "seed-2"


class _SelfMadeClaim:
    """A user-written look-alike of `BoundClaim` whose `evaluate` would skip the framework gate."""

    case_model = _Run

    def evaluate(self, batch: CaseBatch[_Run], policy: StatusPolicy) -> ClaimResult:
        raise AssertionError("check must not call a bound claim that bind did not make")


def test_check_and_accumulator_accept_only_claims_made_by_bind() -> None:
    batch = CaseBatch[_Run](
        schema_ref=_Run.case_schema,
        cases=(Case[_Run](case_id="seed-1", value=_Run(values=(0.9,))),),
        coverage=Coverage(expected=1, obtained=1, complete=True),
    )

    with pytest.raises(TypeError):
        check(_SelfMadeClaim(), batch)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Accumulator.start(_SelfMadeClaim())  # type: ignore[arg-type]


def test_a_bound_claim_cannot_be_made_by_calling_the_class() -> None:
    with pytest.raises(TypeError):
        BoundClaim()


def test_a_bound_claim_cannot_be_subclassed() -> None:
    with pytest.raises(TypeError):

        class _Forged(BoundClaim[_Run]):  # type: ignore[misc]
            pass
