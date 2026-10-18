"""The artifact a claim is bound against, and the claim text it holds."""

from __future__ import annotations

from typing import Protocol

from aratest.claims._declaration import Declaration
from aratest.claims._evidence import MeasurementSet


class ClaimText(Protocol):
    """A claim as the artifact states it.

    `conditions` is the claim's stated conditions when the artifact records
    them, else `None`. A comparative relation classifies widened values
    against the conditions before the statement, so a binding saves them
    separately: they cannot be recovered from the statement.
    """

    @property
    def claim_id(self) -> str:
        """The claim's opaque identifier."""
        ...

    @property
    def statement(self) -> str:
        """The claim's statement, verbatim."""
        ...

    @property
    def conditions(self) -> str | None:
        """The claim's stated conditions, or `None` when the artifact records none."""
        ...


class UnknownClaim(LookupError):
    """`Artifact.claim` was asked for a claim the artifact does not have."""

    def __init__(self, claim_id: str) -> None:
        super().__init__(f"the artifact has no claim {claim_id!r}")
        self.claim_id = claim_id


class Artifact(Protocol):
    """A research artifact that claims are bound against.

    The artifact need not be an ARA: binding needs only its revision and its
    claims. An artifact that also reports numbers is a `MeasuredArtifact`,
    and one that declares how its claims are tested is a
    `DeclaringArtifact`. An ARA is both, and so is an in-memory artifact.
    """

    @property
    def revision(self) -> str:
        """The artifact revision a binding records."""
        ...

    def claim(self, claim_id: str) -> ClaimText:
        """The claim with `claim_id`; raise `UnknownClaim` when there is none."""
        ...


class MeasuredArtifact(Artifact, Protocol):
    """An artifact that reports numbers, which reported relations resolve."""

    def measurements(self) -> MeasurementSet:
        """Every reported number in the artifact."""
        ...


class DeclaringArtifact(Artifact, Protocol):
    """An artifact that declares how each of its claims is tested."""

    def declarations(self) -> tuple[Declaration, ...]:
        """How each of the artifact's claims is tested."""
        ...
