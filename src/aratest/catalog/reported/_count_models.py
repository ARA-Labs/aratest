"""Finite exact-count declarations and source-carrying cases and observations."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import BaseModel, Field, model_validator

from aratest.claims import Case, ObservedCount, SchemaRef
from aratest.claims._text import NonEmptyText

ReportedCountComparator = Literal["eq", "lt", "le", "gt", "ge"]
CountSourceIdentity = tuple[str, int, int]


class ReportedCountSelector(BaseModel, frozen=True, extra="forbid"):
    """Select one exact count by metric and a subset of named coordinates."""

    metric: NonEmptyText
    at: dict[NonEmptyText, NonEmptyText]


class ReportedCountMember(BaseModel, frozen=True, extra="forbid"):
    """One required count and its source-grounded trial count."""

    member_id: NonEmptyText
    selector: ReportedCountSelector
    denominator: Annotated[int, Field(gt=0, strict=True)]


class ReportedCountPredicate(BaseModel, frozen=True, extra="forbid"):
    """An exact integer predicate shared by every member's numerator."""

    comparator: ReportedCountComparator
    target: Annotated[int, Field(strict=True)]


class ReportedCountDomain(BaseModel, frozen=True, extra="forbid"):
    """An explicitly enumerated population whose members must all satisfy the predicate."""

    members: Annotated[tuple[ReportedCountMember, ...], Field(min_length=1)]
    predicate: ReportedCountPredicate

    @model_validator(mode="after")
    def _unique_members(self) -> Self:
        if len({member.member_id for member in self.members}) != len(self.members):
            raise ValueError("member IDs must be unique")
        return self


class ReportedCountCase(BaseModel, frozen=True, extra="forbid"):
    """The original source count of one member, without scalar conversion."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="aratest.reported-count-case", version="1")

    member_id: NonEmptyText
    count: ObservedCount


class ReportedCountProblem(BaseModel, frozen=True, extra="forbid"):
    """An unresolved count, denominator mismatch, or repeated physical source."""

    reason: Literal["no_count", "ambiguous", "denominator_mismatch", "duplicate"]
    member_id: NonEmptyText
    detail: NonEmptyText


class ReportedCountResolution(BaseModel, frozen=True, extra="forbid"):
    """Resolved members, the full population size, and all binding problems."""

    cases: tuple[Case[ReportedCountCase], ...]
    expected: Annotated[int, Field(ge=0, strict=True)]
    problems: tuple[ReportedCountProblem, ...]


class ReportedCountTrace(BaseModel, frozen=True, extra="forbid"):
    """The exact facts checked for a member, also used as its conflict identity."""

    member_id: NonEmptyText
    count: ObservedCount
    required_denominator: Annotated[int, Field(gt=0, strict=True)]
    predicate: ReportedCountPredicate
    passed: bool


class ReportedCountMark(BaseModel, frozen=True, extra="forbid"):
    """A hashable observation retaining its actual case ID and canonical trace."""

    member_id: NonEmptyText
    case_id: NonEmptyText
    source_identity: CountSourceIdentity
    passed: bool
    detail: NonEmptyText


class ReportedCountState(BaseModel, frozen=True, extra="forbid"):
    """Set union combines observations without increasing a member's vote."""

    marks: frozenset[ReportedCountMark] = frozenset()


def source_identity(count: ObservedCount) -> CountSourceIdentity:
    """Physical cell identity excludes metric and coordinate aliases."""

    line = count.source.line
    if line is None:
        raise ValueError("an exact count requires its original source line")
    return count.source.path, line, count.column
