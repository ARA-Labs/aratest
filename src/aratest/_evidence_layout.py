"""Explicit evidence layouts shared by the pure parser and evidence map."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field, model_validator

from aratest.claims._text import NonEmptyText


def _require_trimmed(value: str) -> str:
    if value != value.strip():
        raise ValueError("must not start or end with whitespace")
    return value


MapText = Annotated[NonEmptyText, AfterValidator(_require_trimmed)]
"""A nonblank string without surrounding whitespace, compared exactly."""


class HeaderAxis(BaseModel, frozen=True, extra="forbid"):
    """One additional physical header row and the axis its cells supply."""

    row_label: MapText
    axis: MapText


class StackedHeaderLayout(BaseModel, frozen=True, extra="forbid"):
    """Complete column coordinates from consecutive, explicitly named header rows."""

    header_label: MapText
    header_axis: MapText
    rows: tuple[HeaderAxis, ...]
    row_axis: MapText

    @model_validator(mode="after")
    def _distinct_identities(self) -> StackedHeaderLayout:
        axes = (self.header_axis, *(row.axis for row in self.rows), self.row_axis)
        if len(set(axes)) != len(axes):
            raise ValueError("stacked header axes and the data row axis must be distinct")
        labels = (self.header_label, *(row.row_label for row in self.rows))
        if len(set(labels)) != len(labels):
            raise ValueError("stacked header row labels must be distinct")
        return self


class SchemaHeader(BaseModel, frozen=True, extra="forbid"):
    """An exact separator-free, single-row schema header in one named section."""

    section: MapText
    columns: tuple[MapText, ...] = Field(min_length=1)


class EvidenceLayout(BaseModel, frozen=True, extra="forbid"):
    """Opt-in physical layouts; all undeclared blocks keep their ordinary grammar."""

    stacked_headers: StackedHeaderLayout | None = None
    schema_headers: tuple[SchemaHeader, ...] = ()

    @model_validator(mode="after")
    def _distinct_schema_headers(self) -> EvidenceLayout:
        identities = [(header.section, header.columns) for header in self.schema_headers]
        if len(set(identities)) != len(identities):
            raise ValueError("schema header declarations must be distinct")
        return self
