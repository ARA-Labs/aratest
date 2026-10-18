"""No default policy refutes a claim, and feedback names the cases to inspect."""

from __future__ import annotations

from typing import get_args

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from aratest.claims import (
    Holds,
    Inconclusive,
    NoVerdict,
    NoVerdictReason,
    Outcome,
    RecommendedAction,
    Refinement,
    StatusPolicy,
    Violated,
    Witness,
    feedback_for,
)

_CASE_IDS = st.text(min_size=1, max_size=8).filter(lambda text: text.strip() != "")
_WITNESSES = st.lists(_CASE_IDS, min_size=1, max_size=6, unique=True).flatmap(
    lambda case_ids: st.tuples(
        *(
            st.builds(Witness, case_id=st.just(case_id), detail=st.text(max_size=8))
            for case_id in case_ids
        )
    )
)
_OUTCOMES: st.SearchStrategy[Outcome] = st.one_of(
    st.just(Holds()),
    st.just(Inconclusive()),
    st.builds(Violated, witnesses=_WITNESSES),
    st.builds(
        NoVerdict,
        reason=st.sampled_from(get_args(NoVerdictReason)),
        detail=st.text(max_size=12),
    ),
)
_ACTIONS: st.SearchStrategy[RecommendedAction] = st.sampled_from(get_args(RecommendedAction))
_REFINEMENTS = st.none() | st.builds(Refinement, label=_CASE_IDS)


@given(outcome=_OUTCOMES)
def test_the_default_policy_never_refutes(outcome: Outcome) -> None:
    action = StatusPolicy.DEFAULT.recommend(outcome).action

    assert action != "refute"
    if isinstance(outcome, Violated):
        assert action == "review"


def _expected_field(outcome: Outcome) -> str:
    """The policy field the test expects to decide `outcome`."""

    if isinstance(outcome, NoVerdict):
        return f"on_{outcome.stage}_failure"
    return f"on_{outcome.tag}"


@given(
    outcome=_OUTCOMES,
    on_holds=_ACTIONS,
    on_violated=_ACTIONS,
    on_inconclusive=_ACTIONS,
    on_binding_failure=_ACTIONS,
    on_generation_failure=_ACTIONS,
    on_check_failure=_ACTIONS,
)
def test_only_a_violation_can_be_refuted_under_any_policy(
    outcome: Outcome,
    on_holds: RecommendedAction,
    on_violated: RecommendedAction,
    on_inconclusive: RecommendedAction,
    on_binding_failure: RecommendedAction,
    on_generation_failure: RecommendedAction,
    on_check_failure: RecommendedAction,
) -> None:
    actions = {
        "on_holds": on_holds,
        "on_violated": on_violated,
        "on_inconclusive": on_inconclusive,
        "on_binding_failure": on_binding_failure,
        "on_generation_failure": on_generation_failure,
        "on_check_failure": on_check_failure,
    }
    try:
        policy = StatusPolicy(policy_id="lab.policy", version="2", **actions)
    except ValidationError:
        # A policy that would refute a non-violation does not exist.
        assert any(
            action == "refute" for field, action in actions.items() if field != "on_violated"
        )
        return

    recommendation = policy.recommend(outcome)

    assert recommendation.action == actions[_expected_field(outcome)]
    assert (recommendation.policy_id, recommendation.policy_version) == ("lab.policy", "2")
    if recommendation.action == "refute":
        assert isinstance(outcome, Violated)


@pytest.mark.parametrize(
    ("outcome", "action"),
    [
        (Violated(witnesses=(Witness(case_id="seed-3", detail="0.84 < 0.85"),)), "refute"),
        (Holds(), "keep"),
        (Inconclusive(), "keep"),
        (NoVerdict(reason="unclassified"), "fix_declaration"),
        (NoVerdict(reason="gave_up"), "regenerate"),
        (NoVerdict(reason="incomplete_coverage"), "regenerate"),
    ],
)
def test_an_opt_in_refuting_policy_refutes_only_violations(
    outcome: Outcome, action: RecommendedAction
) -> None:
    refuting = StatusPolicy(policy_id="lab.strict", on_violated="refute")

    assert refuting.recommend(outcome).action == action


@given(outcome=_OUTCOMES, note=st.text(max_size=12), refinement=_REFINEMENTS)
def test_feedback_names_exactly_the_witnesses_of_a_violation(
    outcome: Outcome, note: str, refinement: Refinement | None
) -> None:
    feedback = feedback_for(outcome, note, refinement)

    if isinstance(outcome, Violated):
        assert feedback.case_ids == tuple(w.case_id for w in outcome.witnesses)
    else:
        assert feedback.case_ids == ()
