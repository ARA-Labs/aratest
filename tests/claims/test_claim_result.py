"""A claim passes only when it holds, no withheld verdict is a pass, and a result matches its record."""

from __future__ import annotations

from typing import Any, ClassVar, get_args

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError

from aratest.claims import (
    BoundInputs,
    CheckRecord,
    ClaimResult,
    Coverage,
    Declaration,
    Holds,
    Inconclusive,
    NoVerdict,
    NoVerdictReason,
    Outcome,
    PropertyCheck,
    RelationIdentity,
    SavedBinding,
    SavedCase,
    SavedCaseBatch,
    SchemaRef,
    StatusPolicy,
    Violated,
    Witness,
    feedback_for,
    no_verdict_stage,
)


class _Run(BaseModel, frozen=True, extra="forbid"):
    """An inline case model."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.run", version="1")

    value: float


_RELATION = RelationIdentity(kind="comparative", version="1")
_VIOLATED = Violated(witnesses=(Witness(case_id="seed-1", detail="0.84 < 0.85"),))


def _check(outcome: Outcome, claim_id: str = "C03") -> PropertyCheck:
    """A one-case property check of `claim_id` that ended in `outcome`."""

    return PropertyCheck(
        inputs=BoundInputs(
            declaration=Declaration(claim_id=claim_id, kind="comparative", domain={}),
            relation=_RELATION,
            binding=SavedBinding(claim_id=claim_id, revision="r1", domain={}),
            case_schema=_Run.case_schema,
        ),
        batch=SavedCaseBatch(
            schema_ref=_Run.case_schema,
            cases=(SavedCase(case_id="seed-1", value={"value": 0.84}),),
            coverage=Coverage(expected=1, obtained=1, complete=True),
        ),
        policy=StatusPolicy.DEFAULT,
        outcome=outcome,
    )


def _result_fields(outcome: Outcome) -> dict[str, Any]:
    """A result's fields for `outcome`, with a record that matches them."""

    return {
        "claim_id": "C03",
        "relation": _RELATION,
        "outcome": outcome,
        "recommendation": StatusPolicy.DEFAULT.recommend(outcome),
        "feedback": feedback_for(outcome, "", None),
        "record": CheckRecord(checks=(_check(outcome),)),
    }


def _result(outcome: Outcome) -> ClaimResult:
    return ClaimResult(**_result_fields(outcome))


@given(reason=st.sampled_from(get_args(NoVerdictReason)), detail=st.text(max_size=16))
def test_no_withheld_verdict_is_a_pass_or_a_property_failure(
    reason: NoVerdictReason, detail: str
) -> None:
    result = _result(NoVerdict(reason=reason, detail=detail))

    assert not result.passed
    assert not result.property_failed
    assert result.generation_failed == (no_verdict_stage(reason) == "generation")


@pytest.mark.parametrize(
    ("outcome", "passed", "property_failed"),
    [
        (Holds(), True, False),
        (_VIOLATED, False, True),
        (Inconclusive(), False, False),
    ],
)
def test_only_holds_passes_and_only_violated_is_a_property_failure(
    outcome: Outcome, passed: bool, property_failed: bool
) -> None:
    result = _result(outcome)

    assert (result.passed, result.property_failed) == (passed, property_failed)
    assert not result.generation_failed


@pytest.mark.parametrize(
    "changes",
    [
        {"record": CheckRecord(checks=(_check(_VIOLATED), _check(_VIOLATED)))},
        {"record": CheckRecord(checks=(_check(Holds()),))},
        {"record": CheckRecord(checks=(_check(_VIOLATED, claim_id="C04"),))},
        {"relation": RelationIdentity(kind="comparative", version="2")},
        {"note": "recomputed elsewhere"},
        {"statistic": 0.01},
        {"recommendation": StatusPolicy(on_violated="refute").recommend(_VIOLATED)},
        {"feedback": feedback_for(Holds(), "", None)},
    ],
    ids=[
        "two-checks",
        "other-outcome",
        "other-claim",
        "other-relation",
        "other-note",
        "other-statistic",
        "other-recommendation",
        "other-feedback",
    ],
)
def test_a_result_cannot_disagree_with_its_record(changes: dict[str, Any]) -> None:
    ClaimResult(**_result_fields(_VIOLATED))

    with pytest.raises(ValidationError):
        ClaimResult(**{**_result_fields(_VIOLATED), **changes})
