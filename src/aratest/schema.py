"""Pydantic translation of ARA `claims.md` records.

Targets `skills/compiler/references/ara-schema.md` in
https://github.com/ARA-Labs/Agent-Native-Research-Artifact at commit
4988c01a7b0ffca69806df0ff4290cf9dd5bf5ba. The paper-appendix variant
has different field names and a different Status enum and is NOT the source of
truth; the live ARA Compiler emits the repo schema.

Deviation: ara-schema.md requires all eight fields ("Each claim MUST have ALL
fields"), but ARAs compiled before that schema revision ship six-field claims
— no `Conditions`, no `Evidence basis`. Rather than fork the parser for them,
`conditions` and `evidence_basis` are modeled as optional here (`None` when the
bullet is absent) so that both the canonical eight-field form and the older
six-field form parse. Every other
field stays mandatory per the schema.

Deviation (`docs/aratest/research_manager_claim_dialect.md`): a `claims.md`
written by the ARA *research-manager* skill uses a superset of the Compiler's
claim vocabulary. It adds a `Sources` bullet carrying grounded citations,
annotation bullets (`Last revised`, `From staging`, `Crystallized via`, `Taste`,
`Note`), a `testing` status, and a `Proof` that points at evidence files rather than only
at `E{NN}` ids. Modeled here as `sources`, `extensions`, a widened
`ClaimStatus`, and an unrestricted `proof`. See the class docstring for what
each one costs.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from ._id_shape import is_claim_id, is_experiment_id

# `testing` is NOT in ara-schema.md's enum; the research-manager skill writes it
# for a claim that is under test. Widening the Literal
# only widens the domain `Claim.status` CARRIES. Nothing dispatches
# exhaustively on it: `report.py` reads it into `ClaimEntry.current_status` and
# only ever PROPOSES `"refuted"` or nothing, so no mapping goes stale here.
ClaimStatus = Literal["hypothesis", "testing", "supported", "refuted"]


def _check_claim_id(value: str) -> str:
    if not is_claim_id(value):
        raise ValueError(f"claim id must match C{{NN}}: {value!r}")
    return value


ClaimId = Annotated[str, AfterValidator(_check_claim_id)]
NonEmptyClaimText = Annotated[str, StringConstraints(min_length=1)]
OptionalNonEmptyClaimText = NonEmptyClaimText | None


class Claim(BaseModel):
    """A single record from `logic/claims.md`.

    Per ara-schema.md, "Each claim MUST have ALL fields", with two documented
    exceptions:

    - `dependencies` MAY be empty when the claim rests only on its own
      evidence ("omit if it rests only on its own evidence"). We model that
      as `list[str]` defaulting to `[]` rather than `None`, so downstream
      code does not have to None-guard.
    - `conditions` and `evidence_basis` are optional (`str | None`,
      defaulting to `None`). ARAs compiled before the eight-field schema
      revision ship claims without these two bullets; the schema is relaxed
      to admit them rather than forking the parser. When present, both
      fields must still be non-empty (an empty-but-present bullet is a parse
      error).
    - `sources` and `extensions` are the research-manager dialect's two extra
      homes, and `proof` is not restricted to `E{NN}`.
      See below.

    **The research-manager dialect.** `sources` holds the
    `Sources` bullet's entries verbatim and `extensions` holds the dialect's
    annotation bullets under their normalized labels. Both default to empty, so
    a Compiler-written artifact is unaffected. Neither is free-form: the parser
    keeps an allow-list and still raises on a label in neither vocabulary, so an
    unknown bullet stays visible instead of being swept into `extensions`.

    `proof` gives up its `E{NN}` regex, and that is the one real cost. The
    research-manager dialect points `Proof` at evidence files and `trace/`
    nodes, so the regex made most such claims unreadable.
    Enforcement moves rather than disappears: `ara/builtins.py`'s
    `graph/dangling-experiment` check already reports a proof entry absent from
    `logic/experiments.md` as a DEFECT finding, so a typo'd id is named by the
    checker with its claim instead of aborting the whole parse. What is lost is
    the guarantee that `Claim.proof` holds experiment ids and nothing else — ask
    `Claim.experiment_ids` for the subset that does.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ClaimId = Field(description="Claim id matching C{NN} pattern.")
    statement: NonEmptyClaimText
    conditions: OptionalNonEmptyClaimText = None
    status: ClaimStatus
    # frozen on-disk value; means violated: the ARA `Falsification criteria` field.
    falsification_criteria: NonEmptyClaimText
    proof: list[str] = Field(
        min_length=1,
        description="Experiment ids E{NN}, or evidence pointers the dialect writes there.",
    )
    sources: list[str] = Field(
        default_factory=list,
        description="`Sources` entries, verbatim. Empty on a Compiler-written claim.",
    )
    evidence_basis: OptionalNonEmptyClaimText = None
    provenance: OptionalNonEmptyClaimText = None
    dependencies: list[str] = Field(default_factory=list, description="Claim ids this rests on.")
    tags: list[str] = Field(min_length=1)
    extensions: dict[str, str] = Field(
        default_factory=dict,
        description="Declared non-schema annotation bullets, by normalized label.",
    )

    @property
    def experiment_ids(self) -> tuple[str, ...]:
        """The `proof` entries that are `E{NN}` ids, in order.

        `proof` also admits evidence pointers; this is the subset a caller
        may look up in `logic/experiments.md`. Callers that want to report the
        non-matching remainder — `graph/dangling-experiment` does — should read
        `proof` directly rather than filtering here.
        """

        return tuple(e for e in self.proof if is_experiment_id(e))

    @field_validator("proof")
    @classmethod
    def _check_proof(cls, v: list[str]) -> list[str]:
        """Entries must be non-empty. The `E{NN}` shape is NOT required."""

        if any(not e.strip() for e in v):
            raise ValueError(f"proof entries must be non-empty: {v!r}")
        return v

    @field_validator("dependencies")
    @classmethod
    def _check_deps(cls, v: list[str]) -> list[str]:
        bad = [c for c in v if not is_claim_id(c)]
        if bad:
            raise ValueError(f"dependency entries must match C{{NN}}: {bad!r}")
        return v
