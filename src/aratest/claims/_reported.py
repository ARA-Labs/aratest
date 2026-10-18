"""Structural contracts shared by pair and numeric reported evidence."""

from __future__ import annotations

from typing import Any, Protocol, TypeGuard, runtime_checkable

from pydantic import BaseModel

from aratest.claims._cases import Case
from aratest.claims._evidence import MeasurementSet
from aratest.claims._relation import Relation


@runtime_checkable
class ReportedProblem(Protocol):
    """A resolution diagnostic suitable for a coverage reason."""

    @property
    def detail(self) -> str:
        """Describe the unresolved evidence obligation."""
        ...


@runtime_checkable
class ReportedResolution[C: BaseModel](Protocol):
    """Resolved cases, the declared population, and unresolved obligations."""

    @property
    def cases(self) -> tuple[Case[C], ...]:
        """Return only fully resolved cases."""
        ...

    @property
    def expected(self) -> int:
        """Count all declared cases, including unresolved cases."""
        ...

    @property
    def problems(self) -> tuple[ReportedProblem, ...]:
        """Name every unresolved evidence obligation."""
        ...


class ReportedRelation[D: BaseModel, C: BaseModel](Relation[D, C, Any], Protocol):
    """A relation that resolves its case model from reported measurements.

    Observation state is erased only at this routing boundary; concrete
    relations retain their own typed observations and states.
    """

    def resolve(self, domain: D, measurements: MeasurementSet) -> ReportedResolution[C]:
        """Resolve the declared population without discarding missing evidence."""
        ...


def is_reported_relation(value: object) -> TypeGuard[ReportedRelation[Any, Any]]:
    """Recognize the reported capability, not a particular case representation.

    This checks the relation surface and a callable resolver. The generator
    separately validates the resolver's result before constructing a batch.
    """

    if isinstance(value, type):
        return False
    for attribute in ("kind", "version"):
        text = getattr(value, attribute, None)
        if not isinstance(text, str) or not text.strip():
            return False
    for attribute in ("domain_model", "case_model"):
        model = getattr(value, attribute, None)
        if not isinstance(model, type) or not issubclass(model, BaseModel):
            return False
    return all(
        callable(getattr(value, method, None))
        for method in ("bind", "observe", "fold", "refine", "resolve")
    )
