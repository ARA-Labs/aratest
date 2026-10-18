"""The status policy: what a claim check recommends doing with the claim's status."""

from __future__ import annotations

from typing import ClassVar, Final, Literal, assert_never

from pydantic import BaseModel, model_validator

from aratest.claims._outcomes import (
    Holds,
    Inconclusive,
    NoVerdict,
    Outcome,
    Refinement,
    Violated,
)
from aratest.claims._text import NonEmptyText

RecommendedAction = Literal["keep", "review", "refute", "fix_declaration", "regenerate"]
"""What a policy recommends after a check.

- `keep`: leave the claim's status as it is;
- `review`: the researcher should inspect the witnesses;
- `refute`: a non-default policy marks the claim refuted;
- `fix_declaration`: the declaration cannot be bound;
- `regenerate`: produce cases again.
"""


class Recommendation(BaseModel, frozen=True, extra="forbid"):
    """A policy's recommended action, stamped with the policy that made it."""

    action: RecommendedAction
    policy_id: NonEmptyText
    policy_version: NonEmptyText


class Feedback(BaseModel, frozen=True, extra="forbid"):
    """What the researcher should look at after a check.

    `case_ids` names the cases to inspect: the witnesses of a violation, in
    witness order, and nothing for any other outcome.
    """

    summary: str
    case_ids: tuple[str, ...]


_ACTION_FIELDS: Final[tuple[str, ...]] = (
    "on_holds",
    "on_inconclusive",
    "on_binding_failure",
    "on_generation_failure",
    "on_check_failure",
)


class StatusPolicy(BaseModel, frozen=True, extra="forbid"):
    """Maps a check's outcome to a recommended action on the claim's status.

    The default policy, `StatusPolicy.DEFAULT`, never refutes a claim: a
    violation is feedback for review. A policy may opt in to `refute`, and
    only for a violation; any other field set to `refute` is rejected. A
    `NoVerdict` is mapped by the stage that failed.
    """

    DEFAULT: ClassVar[StatusPolicy]

    policy_id: NonEmptyText = "aratest.default"
    version: NonEmptyText = "1"
    on_holds: RecommendedAction = "keep"
    on_violated: RecommendedAction = "review"
    on_inconclusive: RecommendedAction = "keep"
    on_binding_failure: RecommendedAction = "fix_declaration"
    on_generation_failure: RecommendedAction = "regenerate"
    on_check_failure: RecommendedAction = "regenerate"

    @model_validator(mode="after")
    def _refute_only_on_violation(self) -> StatusPolicy:
        for field in _ACTION_FIELDS:
            if getattr(self, field) == "refute":
                raise ValueError(f"{field} cannot be 'refute': only a violation can refute")
        return self

    def recommend(self, outcome: Outcome) -> Recommendation:
        """The action this policy recommends for `outcome`."""

        return Recommendation(
            action=self._action_for(outcome),
            policy_id=self.policy_id,
            policy_version=self.version,
        )

    def _action_for(self, outcome: Outcome) -> RecommendedAction:
        match outcome:
            case Holds():
                return self.on_holds
            case Violated():
                return self.on_violated
            case Inconclusive():
                return self.on_inconclusive
            case NoVerdict():
                stage = outcome.stage
                match stage:
                    case "binding":
                        return self.on_binding_failure
                    case "generation":
                        return self.on_generation_failure
                    case "check":
                        return self.on_check_failure
                    case _:
                        assert_never(stage)
            case _:
                assert_never(outcome)


StatusPolicy.DEFAULT = StatusPolicy()


def feedback_for(outcome: Outcome, note: str, refinement: Refinement | None) -> Feedback:
    """The feedback for `outcome`, given the fold's `note` and the refinement.

    A violation names its witnesses' case IDs in witness order; every other
    outcome names no cases.
    """

    context = [part for part in (note, refinement.label if refinement else "") if part]
    match outcome:
        case Violated():
            witnesses = [f"{w.case_id}: {w.detail}" for w in outcome.witnesses]
            return Feedback(
                summary="; ".join([*witnesses, *context]),
                case_ids=tuple(w.case_id for w in outcome.witnesses),
            )
        case NoVerdict():
            return Feedback(summary=f"no verdict ({outcome.reason}): {outcome.detail}", case_ids=())
        case Holds() | Inconclusive():
            return Feedback(summary="; ".join(context), case_ids=())
        case _:
            assert_never(outcome)
