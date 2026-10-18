"""An artifact built in memory, for callers with no ARA directory."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping

from pydantic import BaseModel, model_validator

from aratest.claims._artifact import UnknownClaim
from aratest.claims._declaration import Declaration
from aratest.claims._evidence import MeasurementSet
from aratest.claims._text import NonEmptyText


class MemoryClaim(BaseModel, frozen=True, extra="forbid"):
    """A claim supplied by a library caller."""

    claim_id: NonEmptyText
    statement: str
    conditions: str | None = None


class InMemoryArtifact(BaseModel, frozen=True, extra="forbid"):
    """Claims and optional reported evidence supplied without an ARA directory.

    It is a `MeasuredArtifact` and a `DeclaringArtifact`, so `bind` and
    `ReportedEvidence` accept it wherever they accept an `AraArtifact`.
    Claim IDs are distinct.
    """

    claims: tuple[MemoryClaim, ...] = ()
    reported: MeasurementSet = MeasurementSet()
    declared: tuple[Declaration, ...] = ()

    @model_validator(mode="after")
    def _distinct_claims(self) -> InMemoryArtifact:
        seen: set[str] = set()
        for claim in self.claims:
            if claim.claim_id in seen:
                raise ValueError(f"claim {claim.claim_id!r} is given twice")
            seen.add(claim.claim_id)
        return self

    @classmethod
    def of_claims(cls, statements: Mapping[str, str]) -> InMemoryArtifact:
        """An artifact holding one claim per `claim_id: statement` pair."""

        return cls(
            claims=tuple(
                MemoryClaim(claim_id=claim_id, statement=statement)
                for claim_id, statement in statements.items()
            )
        )

    @property
    def revision(self) -> str:
        """A content digest of this model's JSON representation, prefixed `memory:`."""

        digest = hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()
        return f"memory:{digest}"

    def claim(self, claim_id: str) -> MemoryClaim:
        """The claim with `claim_id`; raise `UnknownClaim` when there is none."""

        for claim in self.claims:
            if claim.claim_id == claim_id:
                return claim
        raise UnknownClaim(claim_id)

    def measurements(self) -> MeasurementSet:
        """The reported measurements and counts supplied at construction."""

        return self.reported

    def declarations(self) -> tuple[Declaration, ...]:
        """The declarations supplied at construction."""

        return self.declared
