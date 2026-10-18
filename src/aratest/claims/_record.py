"""The versioned check record: every input needed to recheck a property.

A `CheckRecord` is self-contained. Rechecking it needs the relation at the
recorded kind and version, and nothing else: not the artifact, the generator,
or the agent that produced the cases. Saving, loading, and replaying records
are in `aratest.records`, which re-exports these models.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from aratest.claims._binding import Binding
from aratest.claims._cases import SavedCaseBatch, SchemaRef
from aratest.claims._declaration import Declaration
from aratest.claims._evidence import Measurement, ObservedCount, _no_counts
from aratest.claims._json import FiniteJsonObject, lossless_json_object
from aratest.claims._outcomes import Outcome, Refinement, Violated
from aratest.claims._policy import StatusPolicy
from aratest.claims._text import NonEmptyText


class RelationIdentity(BaseModel, frozen=True, extra="forbid"):
    """Which relation decided a claim: its kind, version, and source digest.

    `bind` fills `source_digest` with `relation_source_digest(relation)`.
    `version` is the replay compatibility contract; a different digest under
    the same version is a drift warning. `None` means no digest was recorded,
    which replay treats as drift.
    """

    kind: NonEmptyText
    version: NonEmptyText
    source_digest: NonEmptyText | None = None


class SavedBinding(BaseModel, frozen=True, extra="forbid"):
    """A `Binding` with its typed domain saved as finite JSON data.

    It has every field of `Binding`. The domain is the validated domain,
    with defaults filled in, as JSON data, so a record holds it without
    importing the relation's domain model. Replay validates it back through
    the installed relation's `domain_model` before evaluating.
    """

    claim_id: NonEmptyText
    revision: NonEmptyText
    domain: FiniteJsonObject
    claim_statement: str | None = None
    claim_conditions: str | None = None
    measurements: tuple[Measurement, ...] = ()
    counts: tuple[ObservedCount, ...] = Field(default=(), exclude_if=_no_counts)

    @classmethod
    def of[D: BaseModel, C: BaseModel](cls, binding: Binding[D, C]) -> SavedBinding:
        """Save `binding`, whose domain must survive a JSON round trip unchanged.

        Raise `ValueError` when the domain holds a non-finite number or a
        value its JSON form does not restore.
        """

        return cls(
            claim_id=binding.claim_id,
            revision=binding.revision,
            domain=lossless_json_object(
                binding.domain, f"the domain of claim {binding.claim_id!r}"
            ),
            claim_statement=binding.claim_statement,
            claim_conditions=binding.claim_conditions,
            measurements=binding.measurements,
            counts=binding.counts,
        )


class BoundInputs(BaseModel, frozen=True, extra="forbid"):
    """What `bind` fixed before any case was seen.

    `declaration` holds the domain as declared; `binding` holds it as the
    relation validated it, with the claim text and every measurement the
    relation read. `case_schema` is the relation's case-model schema.
    """

    declaration: Declaration
    relation: RelationIdentity
    binding: SavedBinding
    case_schema: SchemaRef

    @model_validator(mode="after")
    def _one_claim_one_kind(self) -> BoundInputs:
        if self.declaration.kind != self.relation.kind:
            raise ValueError(
                f"the declaration's kind {self.declaration.kind!r} is not the "
                f"relation's kind {self.relation.kind!r}"
            )
        if self.binding.claim_id != self.declaration.claim_id:
            raise ValueError(
                f"the binding is for claim {self.binding.claim_id!r}, "
                f"not the declaration's claim {self.declaration.claim_id!r}"
            )
        return self


class PropertyCheck(BaseModel, frozen=True, extra="forbid"):
    """One property checked once: its inputs, its whole batch, and its original result.

    `batch` is the complete input batch in the order the relation observed
    it, with coverage. A failing aggregate keeps every case it read; nothing
    is shrunk away. `policy` lets recommendations be recomputed. `outcome`,
    `note`, `refinement`, and `statistic` are the original result, kept for
    comparison with a recheck.
    """

    inputs: BoundInputs
    batch: SavedCaseBatch
    policy: StatusPolicy
    outcome: Outcome
    note: str = ""
    refinement: Refinement | None = None
    statistic: FiniteFloat | None = None

    @model_validator(mode="after")
    def _consistent(self) -> PropertyCheck:
        if self.batch.schema_ref != self.inputs.case_schema:
            raise ValueError(
                f"the batch has schema {self.batch.schema_ref.id}@{self.batch.schema_ref.version}, "
                f"but the relation's cases have schema "
                f"{self.inputs.case_schema.id}@{self.inputs.case_schema.version}"
            )
        if isinstance(self.outcome, Violated):
            case_ids = {case.case_id for case in self.batch.cases}
            for witness in self.outcome.witnesses:
                if witness.case_id not in case_ids:
                    raise ValueError(f"witness case {witness.case_id!r} is not in the batch")
        return self


CheckRecordFormatVersion = Literal[1]
"""The `CheckRecord` format versions this package reads."""


class CheckRecord(BaseModel, frozen=True, extra="forbid"):
    """A versioned record of one or more property checks.

    Replay validates the record, resolves each check's `relation.kind` at
    `relation.version`, and reruns observe, fold, and refine on the saved
    `batch` with the saved `binding`. The stored outcome is
    comparison data, never the answer.

    A record never stores the agent, model, prompt, environment, or
    execution trace that produced the cases: none of them is needed to
    recheck a property.
    """

    format_version: CheckRecordFormatVersion = 1
    checks: Annotated[tuple[PropertyCheck, ...], Field(min_length=1)]
