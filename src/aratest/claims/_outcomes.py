"""The verdicts a relation's fold can return, and the framework's `NoVerdict`.

A fold decides `Holds`, `Violated`, or `Inconclusive`. It cannot return a
`NoVerdict`: only the framework withholds a verdict, and a `NoVerdict` names
the stage that failed. `Violated` is the only property failure.
"""

from __future__ import annotations

from typing import Annotated, Literal, assert_never

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from aratest.claims._text import NonEmptyText


class Witness(BaseModel, frozen=True, extra="forbid"):
    """A case that violates a claim, with the comparison that failed.

    `detail` names the failed comparison, for example `0.84 < 0.85`.
    """

    case_id: NonEmptyText
    detail: str = ""


class Holds(BaseModel, frozen=True, extra="forbid"):
    """The relation holds on every observed case."""

    tag: Literal["holds"] = "holds"


class Violated(BaseModel, frozen=True, extra="forbid"):
    """The relation is violated, and these cases show it.

    A violation names at least one witness, and no case twice.
    """

    tag: Literal["violated"] = "violated"
    witnesses: tuple[Witness, ...]

    @model_validator(mode="after")
    def _distinct_witnesses(self) -> Violated:
        if not self.witnesses:
            raise ValueError("a violation names at least one witness")
        seen: set[str] = set()
        for witness in self.witnesses:
            if witness.case_id in seen:
                raise ValueError(f"case {witness.case_id!r} witnesses the violation twice")
            seen.add(witness.case_id)
        return self


class Inconclusive(BaseModel, frozen=True, extra="forbid"):
    """The observed cases neither establish nor violate the relation."""

    tag: Literal["inconclusive"] = "inconclusive"


type RelationOutcome = Annotated[Holds | Violated | Inconclusive, Field(discriminator="tag")]


class Decided(BaseModel, frozen=True, extra="forbid"):
    """What a relation's fold decided.

    `basis` is a label the relation sets in `fold` and reads back in `refine`;
    the framework never interprets it. `statistic` is the relation's defined
    scalar result, finite when present, and never parsed from `note`; a
    relation with no scalar leaves it `None`. Catalog folds produce canonical
    notes and deterministic statistics. A fold whose arithmetic overflows does
    not report infinity: it decides `Inconclusive` with basis
    `numerical_range` and no statistic.
    """

    outcome: RelationOutcome
    basis: str = ""
    note: str = ""
    statistic: FiniteFloat | None = None


class Refinement(BaseModel, frozen=True, extra="forbid"):
    """A label that explains a decided outcome without changing it.

    An over-claim, for example, is a `Violated` outcome with an `over_claim`
    refinement.
    """

    label: NonEmptyText
    note: str = ""


NoVerdictReason = Literal[
    # binding: the declaration cannot be bound
    "invalid_declaration",
    "missing_evidence",
    "pending",
    "unclassified",
    "exploratory",
    # generation: cases could not be produced
    "not_admitted",
    "environment_unbuildable",
    "exceeds_compute",
    "baseline_not_reproduced",
    "rejected_case",
    "gave_up",
    # check: cases arrived but cannot support a verdict
    "no_cases",
    "incomplete_coverage",
]
"""Why the framework withheld a verdict."""

NoVerdictStage = Literal["binding", "generation", "check"]
"""Where the cause of a `NoVerdict` arose, not which function reported it."""


def no_verdict_stage(reason: NoVerdictReason) -> NoVerdictStage:
    """The stage at which `reason` arose.

    `rejected_case` is a generation failure even when `check`'s gate reports
    it, because the generator produced the rejected cases.
    """

    match reason:
        case (
            "invalid_declaration" | "missing_evidence" | "pending" | "unclassified" | "exploratory"
        ):
            return "binding"
        case (
            "not_admitted"
            | "environment_unbuildable"
            | "exceeds_compute"
            | "baseline_not_reproduced"
            | "rejected_case"
            | "gave_up"
        ):
            return "generation"
        case "no_cases" | "incomplete_coverage":
            return "check"
        case _:
            assert_never(reason)


class NoVerdict(BaseModel, frozen=True, extra="forbid"):
    """The framework withheld a verdict; never a pass and never a property failure.

    `reason` is typed, and `stage` says whether binding, generation, or the
    check gate failed. `detail` is free text for the researcher.
    """

    tag: Literal["no_verdict"] = "no_verdict"
    reason: NoVerdictReason
    detail: str = ""

    @property
    def stage(self) -> NoVerdictStage:
        """The stage at which this outcome's reason arose."""

        return no_verdict_stage(self.reason)


type Outcome = Annotated[Holds | Violated | Inconclusive | NoVerdict, Field(discriminator="tag")]
"""Every outcome of a claim check: a relation's verdict or the framework's `NoVerdict`."""
