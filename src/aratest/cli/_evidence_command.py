"""Inspect evidence coordinates and uncertainty without deciding a property."""

from pathlib import Path
from typing import Annotated

import typer
from pydantic import BaseModel, FiniteFloat

from aratest.ara import AraArtifact, EvidenceMap, Labels, SkippedCells
from aratest.claims import MeasurementSet
from aratest.cli._authoring import authoring_errors
from aratest.evidence import displayed_decimals, parse_table_blocks


class BestAverageOutput(BaseModel, frozen=True, extra="forbid"):
    best: FiniteFloat
    average: FiniteFloat


class CellOutput(BaseModel, frozen=True, extra="forbid"):
    at: dict[str, str]
    raw: str
    value: FiniteFloat | None
    std: FiniteFloat | None
    approximate: bool
    displayed_decimals: int | None
    count: tuple[int, int] | None
    best_average: BestAverageOutput | None
    line: int
    column: int


class BlockOutput(BaseModel, frozen=True, extra="forbid"):
    axes: tuple[str, ...]
    cells: tuple[CellOutput, ...]


class TableOutput(BaseModel, frozen=True, extra="forbid"):
    path: str
    blocks: tuple[BlockOutput, ...]


class EvidenceOutput(BaseModel, frozen=True, extra="forbid"):
    source: str
    tables: tuple[TableOutput, ...] = ()
    evidence: EvidenceMap | None = None
    labels: Labels | None = None
    measurements: MeasurementSet | None = None
    skipped_cells: tuple[SkippedCells, ...] = ()


def _table(path: Path, name: str) -> TableOutput:
    path = path.resolve()
    if not path.is_file():
        raise ValueError(f"{path}: evidence must be a regular file")
    blocks = parse_table_blocks(path.read_text(encoding="utf-8"), name)
    return TableOutput(
        path=name,
        blocks=tuple(
            BlockOutput(
                axes=block.axes,
                cells=tuple(
                    CellOutput(
                        at=dict(coordinate),
                        raw=cell.raw,
                        value=cell.value,
                        std=cell.std,
                        approximate=cell.approximate,
                        displayed_decimals=(
                            displayed_decimals(cell.raw) if cell.value is not None else None
                        ),
                        count=cell.count,
                        best_average=(
                            None
                            if cell.best_average is None
                            else BestAverageOutput(
                                best=cell.best_average.best, average=cell.best_average.average
                            )
                        ),
                        line=block.positions[coordinate].line,
                        column=block.positions[coordinate].column,
                    )
                    for coordinate, cell in block.cells.items()
                ),
            )
            for block in blocks
        ),
    )


def _raw_tables(path: Path) -> tuple[TableOutput, ...]:
    if path.is_file():
        return (_table(path, path.name),)
    root = path.resolve()
    files = sorted(
        file
        for directory in ("tables", "figures", "results")
        for file in (root / "evidence" / directory).glob("*.md")
    )
    if not files:
        raise ValueError(f"{path}: no Markdown evidence tables, figures, or results")
    tables: list[TableOutput] = []
    for file in files:
        if not file.resolve().is_relative_to(root):
            raise ValueError(f"{file}: resolves outside the ARA directory")
        tables.append(_table(file, file.relative_to(root).as_posix()))
    return tuple(tables)


def evidence_command(
    path: Annotated[
        Path, typer.Argument(exists=True, help="A Markdown evidence file or an ARA directory.")
    ],
    spec: Annotated[
        Path | None,
        typer.Option(
            "--spec", help="Read an ARA directory using this spec instead of its default."
        ),
    ] = None,
) -> None:
    """Print parsed evidence, axes, labels, and uncertainty as JSON; never evaluate it."""

    with authoring_errors():
        if path.is_file() and spec is not None:
            raise ValueError("--spec requires an ARA directory, not an evidence file")
        default_spec = path / "aratest" / "spec.yaml"
        if path.is_dir() and (
            spec is not None or default_spec.exists() or default_spec.is_symlink()
        ):
            artifact = AraArtifact.load(path, spec_path=spec)
            output = EvidenceOutput(
                source=str(path),
                evidence=artifact.spec.evidence,
                labels=artifact.spec.labels,
                measurements=artifact.measurements(),
                skipped_cells=artifact.skipped_cells(),
            )
        else:
            output = EvidenceOutput(source=str(path), tables=_raw_tables(path))
        typer.echo(output.model_dump_json(indent=2))
