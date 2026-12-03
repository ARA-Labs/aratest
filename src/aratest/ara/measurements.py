"""Read the evidence files an evidence map lists into a `MeasurementSet`.

Tables (`evidence/tables/*.md`), figure data tables (`evidence/figures/*.md`),
and run tables (`evidence/results/*.md`) share one Markdown table shape. Each
numeric cell becomes one `Measurement`; the map supplies the metric, the
canonical axis names, and constant coordinates, and `Labels` merges spellings.
Every problem in the map or the files is collected. `read_measurements` raises
them together as an `EvidenceMapError` and never returns a partial set;
`read_available_measurements` leaves the files with problems out and returns
them beside the set, with the metrics each could have supplied.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from decimal import Decimal
from itertools import chain
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationError

from aratest._evidence_cells import displayed_decimals, prints_percent
from aratest.ara._source_components import has_approximation_marker, source_component
from aratest.ara.evidence_map import (
    METRIC_LABELS,
    EvidenceEntry,
    EvidenceMap,
    EvidenceProjection,
    Labels,
    MetricFromAxis,
    NumericAxisSource,
    source_kind,
)
from aratest.claims import (
    Measurement,
    MeasurementSet,
    ObservedCount,
    SourceQualification,
    SourceRef,
    Spread,
)
from aratest.evidence import (
    Cell,
    CellPosition,
    Coordinate,
    EvidenceBlock,
    EvidenceTableParseError,
    parse_table_blocks,
)

EvidenceProblemReason = Literal[
    "missing_file",
    "unsafe_path",
    "invalid_number",
    "unparseable",
    "unknown_axis",
    "missing_metric_axis",
    "axis_collision",
    "duplicate_coordinate",
    "invalid_projection",
    "invalid_qualification",
    "unmatched_selector",
    "duplicate_source",
]
"""Why an evidence map entry could not be read into measurements."""


class EvidenceProblem(BaseModel, frozen=True, extra="forbid"):
    """One problem with one evidence map entry. `detail` is for the researcher."""

    path: str
    reason: EvidenceProblemReason
    detail: str


class EvidenceMapError(ValueError):
    """The evidence map does not read cleanly; `problems` lists every problem found."""

    def __init__(self, problems: tuple[EvidenceProblem, ...]) -> None:
        self.problems: tuple[EvidenceProblem, ...] = tuple(
            sorted(problems, key=lambda problem: (problem.path, problem.reason, problem.detail))
        )
        lines = "\n".join(
            f"- {problem.path}: {problem.reason}: {problem.detail}" for problem in self.problems
        )
        super().__init__(f"{len(self.problems)} evidence map problem(s):\n{lines}")


class SkippedCells(BaseModel, frozen=True, extra="forbid"):
    """How many cells of one file contain a digit but carry no number the reader reads.

    Labels, count fractions, best/average pairs, ranges, and multipliers are
    such cells.
    """

    path: str
    count: Annotated[int, Field(ge=0)]


class MeasurementRead(BaseModel, frozen=True, extra="forbid"):
    """What `read_measurements` returns.

    `source_digests` maps each map path to the SHA-256 hex digest of the exact
    bytes the reader parsed.
    """

    measurements: MeasurementSet
    skipped: tuple[SkippedCells, ...]
    source_digests: dict[str, str]


@dataclass(frozen=True)
class UnreadableEntry:
    """An evidence map entry with problems, whose file supplies no measurement.

    `metrics` are the canonical metrics the file could supply once the entry
    is corrected: the metrics the entry names, and every value on an axis the
    file parses into, because the corrected entry may read its metrics from
    any of them. `None` means any metric: the entry reads its metrics from a
    file that cannot be parsed.
    """

    path: str
    problems: tuple[EvidenceProblem, ...]
    metrics: frozenset[str] | None


_ASCII_DIGITS: frozenset[str] = frozenset("0123456789")


@dataclass(frozen=True)
class _FileRead:
    """The measurements of one file, with their positions, and its problems.

    `blocks` is what the file parses into, or `None` when it does not parse.
    """

    measurements: list[tuple[CellPosition, Measurement]]
    skipped: int
    problems: list[EvidenceProblem]
    counts: list[tuple[CellPosition, ObservedCount]]
    blocks: tuple[EvidenceBlock, ...] | None


def _read_contained(root: Path, path: str) -> bytes | EvidenceProblem:
    """The bytes of `path` under `root`, or why it may not or cannot be read.

    The file must resolve, after following every symlink, inside `root` and be
    a regular file. Read and decode errors other than absence propagate.
    """

    try:
        resolved = (root / path).resolve()
    except RuntimeError:
        return EvidenceProblem(path=path, reason="unsafe_path", detail="symlink loop")
    if not resolved.is_relative_to(root):
        return EvidenceProblem(
            path=path, reason="unsafe_path", detail="resolves outside the ARA directory"
        )
    if not resolved.exists():
        return EvidenceProblem(path=path, reason="missing_file", detail="no such file")
    if not resolved.is_file():
        return EvidenceProblem(path=path, reason="unsafe_path", detail="not a regular file")
    return resolved.read_bytes()


def _block_problems(
    path: str, entry: EvidenceEntry, blocks: tuple[EvidenceBlock, ...]
) -> list[EvidenceProblem]:
    """Renames, the metric axis, and constant coordinates checked against the parsed axes."""

    problems: list[EvidenceProblem] = []
    parsed_axes = {axis for block in blocks for axis in block.axes}
    for axis in sorted(set(entry.axes) - parsed_axes):
        problems.append(
            EvidenceProblem(
                path=path,
                reason="unknown_axis",
                detail=f"renamed axis {axis!r} is not a parsed axis of the file",
            )
        )
    metric_axis = entry.metric.axis if isinstance(entry.metric, MetricFromAxis) else None
    for block in blocks:
        if metric_axis is not None and metric_axis not in block.axes:
            problems.append(
                EvidenceProblem(
                    path=path,
                    reason="missing_metric_axis",
                    detail=f"metric axis {metric_axis!r} is not among the block axes {list(block.axes)}",
                )
            )
        names = [entry.axes.get(axis, axis) for axis in block.axes if axis != metric_axis]
        names.extend(entry.at)
        collided = sorted({name for name in names if names.count(name) > 1})
        if collided:
            problems.append(
                EvidenceProblem(
                    path=path,
                    reason="axis_collision",
                    detail=f"axes {collided} appear twice among the block axes {list(block.axes)} after renames and `at`",
                )
            )
    return problems


def _precision(raw: str) -> float | None:
    """The quantum `raw` is printed to, or `None` when it is not a positive finite float."""

    try:
        decimals = displayed_decimals(raw)
        if decimals is None:
            return None
        precision = float(Decimal(1).scaleb(-decimals))
    except (ArithmeticError, ValueError):
        return None
    return precision if math.isfinite(precision) and precision > 0 else None


def _mapped_target(
    entry: EvidenceEntry,
    labels: Labels,
    coordinate: Coordinate,
    projection: EvidenceProjection | None = None,
) -> tuple[str, dict[str, str]]:
    if projection is not None:
        metric, at = projection.metric, projection.at
    else:
        parsed = dict(coordinate)
        if isinstance(entry.metric, MetricFromAxis):
            metric = parsed.pop(entry.metric.axis)
        else:
            metric = entry.metric.name
        at = {entry.axes.get(axis, axis): value for axis, value in parsed.items()}
        at.update(entry.at)
    return (
        labels.canonical(METRIC_LABELS, metric),
        {axis: labels.canonical(axis, value) for axis, value in at.items()},
    )


def _measurement(
    path: str,
    entry: EvidenceEntry,
    labels: Labels,
    coordinate: Coordinate,
    cell: Cell,
    position: CellPosition,
    value: float,
    *,
    raw: str | None = None,
    qualifications: tuple[SourceQualification, ...] = (),
    projection: EvidenceProjection | None = None,
) -> Measurement | EvidenceProblem:
    """The measurement one numeric cell reports, or why its numbers are not admissible."""

    where = f"line {position.line}, cell {cell.raw!r}"
    precision = _precision(cell.raw)
    if not math.isfinite(value) or precision is None:
        return EvidenceProblem(
            path=path,
            reason="invalid_number",
            detail=f"{where}: the value or its printed precision is not a positive finite number",
        )
    if cell.std is not None and not (math.isfinite(cell.std) and cell.std >= 0):
        return EvidenceProblem(
            path=path,
            reason="invalid_number",
            detail=f"{where}: the spread is not a finite nonnegative number",
        )
    metric, canonical = _mapped_target(entry, labels, coordinate, projection)
    blank = sorted(axis for axis, axis_value in canonical.items() if axis_value.strip() == "")
    if metric.strip() == "" or blank:
        return EvidenceProblem(
            path=path,
            reason="unparseable",
            detail=f"{where}: blank metric or coordinate values on axes {blank}",
        )
    return Measurement(
        metric=metric,
        at=canonical,
        value=value,
        precision=precision,
        approximate=cell.approximate or bool(qualifications),
        percent=prints_percent(cell.raw),
        spread=None if cell.std is None else Spread(kind="plus_minus", value=cell.std),
        source=SourceRef(
            kind=source_kind(path),
            path=path,
            line=position.line,
            raw=cell.raw if raw is None else raw,
            qualifications=qualifications,
        ),
    )


def _matches(coordinate: Coordinate, where: dict[str, str]) -> bool:
    parsed = dict(coordinate)
    return all(parsed.get(axis) == value for axis, value in where.items())


def _qualifications(
    path: str,
    entry: EvidenceEntry,
    blocks: tuple[EvidenceBlock, ...],
    lines: list[str],
    problems: list[EvidenceProblem],
) -> dict[CellPosition, tuple[SourceQualification, ...]]:
    selected: dict[CellPosition, tuple[SourceQualification, ...]] = {}
    for scope in entry.qualifications:
        qualification = scope.qualification
        if (
            qualification.line > len(lines)
            or qualification.quote not in lines[qualification.line - 1]
            or not has_approximation_marker(qualification.quote)
        ):
            problems.append(
                EvidenceProblem(
                    path=path,
                    reason="invalid_qualification",
                    detail=f"line {qualification.line}: quote must occur exactly and contain an approximation marker",
                )
            )
        matched = False
        for block in blocks:
            for coordinate, position in block.positions.items():
                if _matches(coordinate, scope.where):
                    matched = True
                    previous = selected.get(position, ())
                    if qualification not in previous:
                        selected[position] = (*previous, qualification)
        if not matched:
            problems.append(
                EvidenceProblem(
                    path=path,
                    reason="unmatched_selector",
                    detail=f"qualification selector {scope.where} matches no source position",
                )
            )
    return selected


def _projections(
    path: str,
    entry: EvidenceEntry,
    labels: Labels,
    blocks: tuple[EvidenceBlock, ...],
    lines: list[str],
    qualifications: dict[CellPosition, tuple[SourceQualification, ...]],
    problems: list[EvidenceProblem],
) -> tuple[list[tuple[CellPosition, Measurement]], set[CellPosition]]:
    if not entry.projections:
        return [], set()

    outputs: list[tuple[CellPosition, Measurement]] = []
    replaced: set[CellPosition] = set()
    owners: dict[tuple[CellPosition, str], int] = {}
    key_counts: dict[int, int] = {}
    for block in blocks:
        for position in block.positions.values():
            key_counts[position.line] = min(
                key_counts.get(position.line, position.column), position.column
            )
    for index, projection in enumerate(entry.projections):
        matched = False
        projected: dict[CellPosition, Measurement] = {}
        for block in blocks:
            for coordinate, cell in block.cells.items():
                if not _matches(coordinate, projection.where):
                    continue
                matched = True
                position = block.positions[coordinate]
                try:
                    token, raw, source_position = source_component(
                        projection.source,
                        coordinate,
                        cell,
                        position,
                        lines,
                        key_counts[position.line],
                    )
                except ValueError as exc:
                    problems.append(
                        EvidenceProblem(
                            path=path,
                            reason="invalid_projection",
                            detail=f"projection {index}, line {position.line}: {exc}",
                        )
                    )
                    continue
                component = (
                    "secondary"
                    if projection.source.kind == "parenthetical_percentage"
                    else "primary"
                )
                identity = (source_position, component)
                owner = owners.setdefault(identity, index)
                if owner != index:
                    problems.append(
                        EvidenceProblem(
                            path=path,
                            reason="duplicate_source",
                            detail=f"projection {index} repeats projection {owner} at line {source_position.line}, column {source_position.column}",
                        )
                    )
                    continue
                if projection.source.kind in {"qualified_scalar", "inline_code_scalar"}:
                    replaced.add(position)
                if token.value is None:
                    problems.append(
                        EvidenceProblem(
                            path=path,
                            reason="invalid_projection",
                            detail=f"projection {index}, line {position.line}: component is not scalar",
                        )
                    )
                    continue
                inherited = qualifications.get(position, ())
                previous = projected.get(source_position)
                if previous is not None:
                    if not isinstance(projection.source, NumericAxisSource):
                        problems.append(
                            EvidenceProblem(
                                path=path,
                                reason="duplicate_source",
                                detail=f"projection {index} repeats source position {source_position}",
                            )
                        )
                    inherited = tuple(dict.fromkeys((*previous.source.qualifications, *inherited)))
                measurement = _measurement(
                    path,
                    entry,
                    labels,
                    coordinate,
                    token,
                    source_position,
                    token.value,
                    raw=raw,
                    qualifications=inherited,
                    projection=projection,
                )
                if isinstance(measurement, EvidenceProblem):
                    problems.append(measurement)
                else:
                    projected[source_position] = measurement
        if not matched:
            problems.append(
                EvidenceProblem(
                    path=path,
                    reason="unmatched_selector",
                    detail=f"projection {index} selector {projection.where} matches no source position",
                )
            )
        outputs.extend(projected.items())
    return outputs, replaced


def _count(
    path: str,
    entry: EvidenceEntry,
    labels: Labels,
    coordinate: Coordinate,
    cell: Cell,
    position: CellPosition,
    qualifications: tuple[SourceQualification, ...],
) -> ObservedCount | EvidenceProblem:
    if cell.count is None:
        raise ValueError("a parsed count cell is required")
    if cell.approximate or qualifications:
        return EvidenceProblem(
            path=path,
            reason="invalid_number",
            detail=f"line {position.line}: exact counts cannot carry approximation",
        )
    metric, at = _mapped_target(entry, labels, coordinate)
    try:
        return ObservedCount(
            metric=metric,
            at=at,
            numerator=cell.count[0],
            denominator=cell.count[1],
            column=position.column,
            source=SourceRef(kind=source_kind(path), path=path, line=position.line, raw=cell.raw),
        )
    except ValidationError as exc:
        return EvidenceProblem(
            path=path, reason="invalid_number", detail=f"line {position.line}: {exc}"
        )


def _read_file(
    path: str, entry: EvidenceEntry, labels: Labels, text: str, table_id: str
) -> _FileRead:
    try:
        blocks = parse_table_blocks(text, table_id, layout=entry.layout)
    except EvidenceTableParseError as exc:
        reason: EvidenceProblemReason = (
            exc.reason
            if exc.reason in ("invalid_number", "duplicate_coordinate")
            else "unparseable"
        )
        problem = EvidenceProblem(path=path, reason=reason, detail=str(exc))
        return _FileRead([], 0, [problem], [], None)
    problems = _block_problems(path, entry, blocks)
    if problems:
        return _FileRead([], 0, problems, [], blocks)

    lines = text.splitlines()
    qualifications = _qualifications(path, entry, blocks, lines, problems)
    measurements, replaced = _projections(
        path, entry, labels, blocks, lines, qualifications, problems
    )
    counts: list[tuple[CellPosition, ObservedCount]] = []
    skipped = 0
    for block in blocks:
        for coordinate, cell in block.cells.items():
            position = block.positions[coordinate]
            if position in replaced:
                continue
            inherited = qualifications.get(position, ())
            if entry.include_counts and cell.count is not None:
                observed = _count(path, entry, labels, coordinate, cell, position, inherited)
                if isinstance(observed, EvidenceProblem):
                    problems.append(observed)
                else:
                    counts.append((position, observed))
                continue
            if cell.value is None:
                skipped += any(character in _ASCII_DIGITS for character in cell.raw)
                continue
            read = _measurement(
                path,
                entry,
                labels,
                coordinate,
                cell,
                position,
                cell.value,
                qualifications=inherited,
            )
            if isinstance(read, EvidenceProblem):
                problems.append(read)
            else:
                measurements.append((position, read))

    first_line: dict[tuple[str, tuple[tuple[str, str], ...]], int] = {}
    observations: chain[tuple[CellPosition, Measurement | ObservedCount]] = chain(
        measurements, counts
    )
    for position, measurement in sorted(
        observations,
        key=lambda item: _position_key(item[0]),
    ):
        key = (measurement.metric, tuple(sorted(measurement.at.items())))
        if key in first_line:
            problems.append(
                EvidenceProblem(
                    path=path,
                    reason="duplicate_coordinate",
                    detail=(
                        f"line {position.line}: metric {measurement.metric!r} at "
                        f"{dict(key[1])} is also reported at line {first_line[key]}"
                    ),
                )
            )
        else:
            first_line[key] = position.line
    return _FileRead(measurements, skipped, problems, counts, blocks)


def _position_key(position: CellPosition) -> tuple[int, int]:
    return (position.line, position.column)


def _possible_metrics(
    entry: EvidenceEntry, labels: Labels, blocks: tuple[EvidenceBlock, ...] | None
) -> frozenset[str] | None:
    """The metrics of an `UnreadableEntry` whose file parses into `blocks`."""

    names = {projection.metric for projection in entry.projections}
    if not isinstance(entry.metric, MetricFromAxis):
        names.add(entry.metric.name)
    elif blocks is None:
        return None
    for block in blocks or ():
        names.update(value for coordinate in block.positions for _, value in coordinate)
    return frozenset(labels.canonical(METRIC_LABELS, name) for name in names)


def read_measurements(ara_dir: Path, evidence: EvidenceMap, labels: Labels) -> MeasurementRead:
    """Read every file `evidence` lists under `ara_dir` into one `MeasurementSet`.

    Each cell with a number becomes a `Measurement`: its metric from the map
    (a constant, or the cell's value on a parsed axis), its coordinates
    renamed by the map, extended by the map's `at`, and canonicalized by
    `labels`; its precision from the printed decimals; its approximate flag
    from a leading `≈` or `~`; and a `plus_minus` spread from a `±`.
    Measurements are ordered by path, then line, then column.

    Raises `EvidenceMapError` with every problem found in any file. Read and
    decode errors other than a missing file propagate unchanged.
    """

    read, unreadable = read_available_measurements(ara_dir, evidence, labels)
    if unreadable:
        raise EvidenceMapError(tuple(problem for entry in unreadable for problem in entry.problems))
    return read


def read_available_measurements(
    ara_dir: Path, evidence: EvidenceMap, labels: Labels
) -> tuple[MeasurementRead, tuple[UnreadableEntry, ...]]:
    """Read every file without problems as `read_measurements` does, and list the others.

    A file with any problem supplies no measurement at all. The set is then
    partial: a property that could read a metric of an `UnreadableEntry` must
    not be decided on it, because the missing numbers could change the answer.
    """

    root = ara_dir.resolve()
    unreadable: list[UnreadableEntry] = []
    measurements: list[Measurement] = []
    counts: list[ObservedCount] = []
    skipped: list[SkippedCells] = []
    digests: dict[str, str] = {}
    for path, entry in sorted(evidence.root.items(), key=lambda item: item[0]):
        content = _read_contained(root, path)
        if isinstance(content, EvidenceProblem):
            unreadable.append(
                UnreadableEntry(path, (content,), _possible_metrics(entry, labels, None))
            )
            continue
        digests[path] = hashlib.sha256(content).hexdigest()
        read = _read_file(path, entry, labels, content.decode("utf-8"), Path(path).stem)
        skipped.append(SkippedCells(path=path, count=read.skipped))
        if read.problems:
            unreadable.append(
                UnreadableEntry(
                    path, tuple(read.problems), _possible_metrics(entry, labels, read.blocks)
                )
            )
            continue
        measurements.extend(
            measurement
            for _, measurement in sorted(read.measurements, key=lambda item: _position_key(item[0]))
        )
        counts.extend(
            count for _, count in sorted(read.counts, key=lambda item: _position_key(item[0]))
        )
    read_files = MeasurementRead(
        measurements=MeasurementSet(measurements=tuple(measurements), counts=tuple(counts)),
        skipped=tuple(skipped),
        source_digests=digests,
    )
    return read_files, tuple(unreadable)
