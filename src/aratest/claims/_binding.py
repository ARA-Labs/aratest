"""The binding: what a relation resolved from the artifact for one claim."""

from __future__ import annotations

from pydantic import BaseModel, Field

from aratest.claims._evidence import Measurement, ObservedCount, _no_counts
from aratest.claims._text import NonEmptyText


class Binding[D: BaseModel, C: BaseModel](BaseModel, frozen=True, extra="forbid"):
    """The serializable snapshot of everything `observe` and `fold` read.

    `claim_id` names the declaration's claim, `revision` the artifact revision
    at bind time, and `domain` the declaration's domain after validation by the
    relation's `domain_model`. Once bound, evaluation never reads the artifact.
    `C` ties a binding to its relation's case model; no field uses it.

    A relation copies every claim statement, claim condition, scalar measurement
    and exact count it uses into this snapshot, so evaluation and replay never
    reopen the artifact. Conditions are saved separately because they cannot
    be recovered from the statement.
    """

    claim_id: NonEmptyText
    revision: NonEmptyText
    domain: D
    claim_statement: str | None = None
    claim_conditions: str | None = None
    measurements: tuple[Measurement, ...] = ()
    counts: tuple[ObservedCount, ...] = Field(default=(), exclude_if=_no_counts)
