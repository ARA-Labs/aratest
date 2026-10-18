"""The result of checking one claim."""

from __future__ import annotations

from pydantic import BaseModel, FiniteFloat, model_validator

from aratest.claims._outcomes import Holds, NoVerdict, Outcome, Refinement, Violated
from aratest.claims._policy import Feedback, Recommendation, feedback_for
from aratest.claims._record import CheckRecord, RelationIdentity
from aratest.claims._text import NonEmptyText


class ClaimResult(BaseModel, frozen=True, extra="forbid"):
    """One claim's outcome, with its refinement, recommendation, and feedback.

    Only `check` produces a `ClaimResult`. Binding failures surface as typed
    errors carrying a `NoVerdict`, and generation failures as typed
    generation outcomes; the CLI renders both.

    `note` is the fold's note. `statistic` is the fold's structured scalar,
    finite when present and never parsed from the note; framework gates leave
    it `None`.

    `record` is the record of the check that produced this result: one
    property check whose claim, relation, outcome, note, refinement, and
    statistic are this result's. The recommendation is the record's policy's
    recommendation and the feedback is `feedback_for` the outcome, so the
    saved and the displayed result cannot disagree.
    """

    claim_id: NonEmptyText
    relation: RelationIdentity
    outcome: Outcome
    note: str = ""
    statistic: FiniteFloat | None = None
    refinement: Refinement | None = None
    recommendation: Recommendation
    feedback: Feedback
    record: CheckRecord

    @model_validator(mode="after")
    def _matches_record(self) -> ClaimResult:
        if len(self.record.checks) != 1:
            raise ValueError(
                f"a result's record holds exactly one check, not {len(self.record.checks)}"
            )
        check = self.record.checks[0]
        expected: tuple[tuple[str, object, object], ...] = (
            ("claim_id", self.claim_id, check.inputs.declaration.claim_id),
            ("relation", self.relation, check.inputs.relation),
            ("outcome", self.outcome, check.outcome),
            ("note", self.note, check.note),
            ("refinement", self.refinement, check.refinement),
            ("statistic", self.statistic, check.statistic),
            ("recommendation", self.recommendation, check.policy.recommend(check.outcome)),
            ("feedback", self.feedback, feedback_for(check.outcome, check.note, check.refinement)),
        )
        mismatched = [name for name, ours, recorded in expected if ours != recorded]
        if mismatched:
            raise ValueError(f"the result disagrees with its record on {', '.join(mismatched)}")
        return self

    @property
    def passed(self) -> bool:
        """True only when the claim holds."""

        return isinstance(self.outcome, Holds)

    @property
    def property_failed(self) -> bool:
        """True only when the property was violated."""

        return isinstance(self.outcome, Violated)

    @property
    def generation_failed(self) -> bool:
        """True when no verdict was reached because cases could not be produced."""

        return isinstance(self.outcome, NoVerdict) and self.outcome.stage == "generation"
