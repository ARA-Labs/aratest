"""The evidence map and labels: what parsing an ARA's evidence files cannot recover.

The map names, per evidence file, which parsed axis carries the metric (or the
one metric the whole file reports), how parsed axes are renamed to canonical
axes, and which constant coordinates every cell of the file shares. `Labels`
merges spellings of one value. Neither ever repeats a reported number.

`spec.yaml` v7 composes both models into its file model.
"""

from __future__ import annotations

from operator import not_
from pathlib import PurePosixPath
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, Field, RootModel, model_validator

from aratest._evidence_layout import EvidenceLayout as EvidenceLayout
from aratest._evidence_layout import HeaderAxis as HeaderAxis
from aratest._evidence_layout import MapText
from aratest._evidence_layout import SchemaHeader as SchemaHeader
from aratest._evidence_layout import StackedHeaderLayout as StackedHeaderLayout
from aratest.claims import SourceQualification

type EvidenceSourceKind = Literal["table", "figure", "run"]
"""The kind of evidence file a map entry reads, fixed by its directory."""

_SOURCE_KIND_BY_DIRECTORY: Final[dict[str, EvidenceSourceKind]] = {
    "tables": "table",
    "figures": "figure",
    "results": "run",
}
_EVIDENCE_DIRECTORY: Final[str] = "evidence"
_EVIDENCE_SUFFIX: Final[str] = ".md"


def _require_evidence_path(value: str) -> str:
    """Accept only a canonical `evidence/{tables,figures,results}/<name>.md` path."""

    if "\\" in value or "\x00" in value:
        raise ValueError("must not contain a backslash or a NUL character")
    path = PurePosixPath(value)
    if path.is_absolute():
        raise ValueError("must be relative to the ARA directory")
    if str(path) != value:
        raise ValueError(f"must be spelled canonically, as {str(path)!r}")
    parts = path.parts
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("must not contain empty, '.', or '..' segments")
    if (
        len(parts) != 3
        or parts[0] != _EVIDENCE_DIRECTORY
        or parts[1] not in _SOURCE_KIND_BY_DIRECTORY
    ):
        directories = ", ".join(
            f"{_EVIDENCE_DIRECTORY}/{directory}/" for directory in _SOURCE_KIND_BY_DIRECTORY
        )
        raise ValueError(f"must name a file directly under one of {directories}")
    if path.suffix != _EVIDENCE_SUFFIX or path.stem in {"", ".", ".."}:
        raise ValueError(f"must name a {_EVIDENCE_SUFFIX} file")
    return value


EvidencePath = Annotated[MapText, AfterValidator(_require_evidence_path)]
"""An ARA-relative POSIX path directly under `evidence/tables/`, `evidence/figures/`,
or `evidence/results/`, ending in `.md`.

Validation is lexical. The reader also checks, before opening the file, that
it resolves inside the ARA directory.
"""


def source_kind(path: EvidencePath) -> EvidenceSourceKind:
    """The kind of evidence `path` holds, from its directory."""

    return _SOURCE_KIND_BY_DIRECTORY[PurePosixPath(path).parts[1]]


class MetricFromAxis(BaseModel, frozen=True, extra="forbid"):
    """The metric of each cell is its value on the parsed axis `axis`.

    That axis leaves the cell's coordinates.
    """

    axis: MapText


class MetricName(BaseModel, frozen=True, extra="forbid"):
    """Every cell of the file reports the one metric `name`."""

    name: MapText


class QualifiedScalarSource(BaseModel, frozen=True, extra="forbid"):
    """A whole scalar token, optionally reported as an up-to value or multiplier."""

    kind: Literal["qualified_scalar"]


class InlineCodeScalarSource(BaseModel, frozen=True, extra="forbid"):
    """One complete scalar inside a balanced inline-code span."""

    kind: Literal["inline_code_scalar"]


class ParentheticalPercentageSource(BaseModel, frozen=True, extra="forbid"):
    """The numeric percentage in a scalar cell's single parenthetical component."""

    kind: Literal["parenthetical_percentage"]


class NumericAxisSource(BaseModel, frozen=True, extra="forbid"):
    """An explicitly declared measurement occupying an original parsed key column."""

    kind: Literal["numeric_axis"]
    axis: MapText
    column: Annotated[int, Field(strict=True, ge=0)]
    role: Literal["measurement"]
    unit: MapText


type ProjectionSource = Annotated[
    QualifiedScalarSource
    | InlineCodeScalarSource
    | ParentheticalPercentageSource
    | NumericAxisSource,
    Field(discriminator="kind"),
]


class EvidenceProjection(BaseModel, frozen=True, extra="forbid"):
    """Map a source component to complete target coordinates, without copying its value.

    `where` matches original parsed coordinates before labels or renames.
    Qualified and inline-code scalars explicitly replace their ordinary primary
    mappings; parenthetical and key-axis components add distinct observations.
    """

    where: dict[MapText, MapText]
    metric: MapText
    at: dict[MapText, MapText]
    source: ProjectionSource


class EvidenceQualification(BaseModel, frozen=True, extra="forbid"):
    """Add source-cited uncertainty to matching original parsed coordinates."""

    where: dict[MapText, MapText]
    qualification: SourceQualification


class EvidenceEntry(BaseModel, frozen=True, extra="forbid"):
    """How to read one evidence file into measurements.

    `axes` renames parsed axes to canonical axes; a parsed axis not listed
    keeps its parsed name. `at` adds constant coordinates to every
    measurement of the file, for a grid an ARA splits across files.
    """

    metric: MetricFromAxis | MetricName
    axes: dict[MapText, MapText] = Field(default_factory=dict)
    at: dict[MapText, MapText] = Field(default_factory=dict)
    projections: tuple[EvidenceProjection, ...] = Field(default=(), exclude_if=not_)
    qualifications: tuple[EvidenceQualification, ...] = Field(default=(), exclude_if=not_)
    include_counts: Annotated[bool, Field(strict=True)] = Field(default=False, exclude_if=not_)
    layout: EvidenceLayout | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _distinct_axes(self) -> EvidenceEntry:
        targets = list(self.axes.values())
        merged = sorted({target for target in targets if targets.count(target) > 1})
        if merged:
            raise ValueError(f"two parsed axes are renamed to one name: {merged}")
        if isinstance(self.metric, MetricFromAxis) and self.metric.axis in self.axes:
            raise ValueError(
                f"the metric axis {self.metric.axis!r} leaves the coordinates; "
                "it cannot also be renamed"
            )
        shadowed = sorted(set(self.at) & set(targets))
        if shadowed:
            raise ValueError(f"`at` keys collide with renamed axes: {shadowed}")
        return self


class EvidenceMap(RootModel[dict[EvidencePath, EvidenceEntry]], frozen=True):
    """One entry per evidence file the reader reads, keyed by its ARA-relative path."""


METRIC_LABELS: Final[str] = "metric"
"""The `Labels` key whose spellings merge metric names rather than an axis's values."""


class Labels(RootModel[dict[MapText, dict[MapText, MapText]]], frozen=True):
    """Per canonical axis, a spelling and the canonical value it stands for.

    The key `metric` merges metric spellings. A canonical value may not itself
    be a spelling of the same axis: labels apply once, never in a chain.
    """

    root: dict[MapText, dict[MapText, MapText]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _no_label_chains(self) -> Labels:
        for axis, spellings in self.root.items():
            chained = sorted(value for value in spellings.values() if value in spellings)
            if chained:
                raise ValueError(
                    f"labels for {axis!r} chain: {chained} are both canonical values and spellings"
                )
        return self

    def canonical(self, axis: str, value: str) -> str:
        """The canonical spelling of `value` on `axis`."""

        return self.root.get(axis, {}).get(value, value)
