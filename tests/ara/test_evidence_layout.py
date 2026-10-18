"""Declared layouts read original rows without synthesized source coordinates."""

from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from pydantic import ValidationError

from aratest.ara import EvidenceEntry, EvidenceMap, EvidenceMapError, Labels, read_measurements
from aratest.evidence import (
    CellPosition,
    EvidenceTableParseError,
    parse_table_blocks,
    parse_table_md,
    table_cell_positions,
)


def test_stacked_headers_preserve_physical_cells_and_whole_labels() -> None:
    text = (
        "# Results\n\n"
        "| Language Model | Model A | Model A | Model B | Model B |\n"
        "|---|---|---|---|---|\n"
        "| Dataset DR | Domain one | Domain two | Domain one | Domain two |\n"
        "| LM Tuning Setup | frozen | tuned | frozen | tuned |\n"
        "| Baseline | 1.200 | ≈2.30 | 3.4 | — |\n"
        "| Candidate | 5.600 | 6.70 | 8.9 | 10 |\n\n"
        "| Arm | Score |\n|---|---|\n| ordinary | 11.00 |\n"
    )
    path = "evidence/tables/results.md"
    entry = EvidenceEntry.model_validate(
        {
            "metric": {"name": "score"},
            "layout": {
                "stacked_headers": {
                    "header_label": "Language Model",
                    "header_axis": "model",
                    "rows": [
                        {"row_label": "Dataset DR", "axis": "dataset"},
                        {"row_label": "LM Tuning Setup", "axis": "tuning"},
                    ],
                    "row_axis": "method",
                }
            },
        }
    )
    with pytest.raises(EvidenceTableParseError):
        parse_table_blocks(text, "results")
    blocks = parse_table_blocks(text, "results", layout=entry.layout)
    assert len(blocks) == 2
    stacked, ordinary = blocks
    assert stacked.axes == ("dataset", "method", "model", "tuning")
    assert ordinary.axes == ("Arm", "column")
    coordinate = tuple(
        sorted(
            {
                "method": "Baseline",
                "model": "Model A",
                "dataset": "Domain two",
                "tuning": "tuned",
            }.items()
        )
    )
    assert stacked.positions[coordinate] == CellPosition(line=7, column=2)
    assert stacked.cells[coordinate].raw == "≈2.30"
    assert stacked.cells[coordinate].value == 2.3
    assert stacked.cells[coordinate].approximate
    assert len(stacked.cells) == 8
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text(text, encoding="utf-8")
        result = read_measurements(root, EvidenceMap.model_validate({path: entry}), Labels())
        assert target.read_bytes() == text.encode("utf-8")
    assert [
        (m.value, m.precision, m.source.line, m.source.raw)
        for m in result.measurements.measurements
    ] == [
        (1.2, 0.001, 7, "1.200"),
        (2.3, 0.01, 7, "≈2.30"),
        (3.4, 0.1, 7, "3.4"),
        (5.6, 0.001, 8, "5.600"),
        (6.7, 0.01, 8, "6.70"),
        (8.9, 0.1, 8, "8.9"),
        (10.0, 1.0, 8, "10"),
        (11.0, 0.01, 12, "11.00"),
    ]
    assert result.measurements.measurements[1].at == dict(coordinate)
    assert result.measurements.measurements[1].approximate
    assert result.skipped[0].count == 0
    assert result.source_digests[path] == hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    ("header", "body"),
    [
        (
            "| Model | A | B |",
            "| Score | train | test |\n| Tuning | fixed | tuned |\n| method | 1 | 2 |",
        ),
        (
            "| Language Model | A | B |",
            "| Tuning | fixed | tuned |\n| Dataset | train | test |\n| method | 1 | 2 |",
        ),
        ("| Language Model | A | B |", "| Dataset | train | test |\n| method | 1 | 2 |"),
        (
            "| Language Model | A | B |",
            "| Dataset | train |\n| Tuning | fixed | tuned |\n| method | 1 | 2 |",
        ),
        (
            "| Language Model | A | B |",
            "| Dataset | train | test |\n| Tuning | fixed | tuned |\n| method | 1 |",
        ),
        (
            "| Language Model | A | A |",
            "| Dataset | train | train |\n| Tuning | fixed | fixed |\n| method | 1 | 2 |",
        ),
        (
            "| Language Model | A | |",
            "| Dataset | train | test |\n| Tuning | fixed | tuned |\n| method | 1 | 2 |",
        ),
        (
            "| Language Model | A | B |",
            "| Dataset | train | |\n| Tuning | fixed | tuned |\n| method | 1 | 2 |",
        ),
        (
            "| Language Model | A | B |",
            "| Dataset | train | test |\n| Tuning | fixed | tuned |\n| Dataset | 1 | 2 |",
        ),
        (
            "| Language Model | A | B |",
            "| Dataset | train | test |\n| Tuning | fixed | tuned |\n| method | 1 | 2 |\n| method | 3 | 4 |",
        ),
    ],
)
def test_stacked_layout_refuses_missing_reordered_ragged_or_ambiguous_rows(
    header: str, body: str
) -> None:
    path = "evidence/tables/invalid.md"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "score"},
                "layout": {
                    "stacked_headers": {
                        "header_label": "Language Model",
                        "header_axis": "model",
                        "rows": [
                            {"row_label": "Dataset", "axis": "dataset"},
                            {"row_label": "Tuning", "axis": "tuning"},
                        ],
                        "row_axis": "method",
                    }
                },
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text(f"{header}\n|---|---|---|\n{body}\n")
        with pytest.raises(EvidenceMapError):
            read_measurements(root, evidence, Labels())


@pytest.mark.parametrize(
    "rows",
    [
        [{"row_label": "Dataset", "axis": "model"}],
        [{"row_label": "Dataset", "axis": "method"}],
        [{"row_label": "Dataset", "axis": "dataset"}, {"row_label": "Tuning", "axis": "dataset"}],
        [{"row_label": "Dataset", "axis": "dataset"}, {"row_label": "Dataset", "axis": "tuning"}],
    ],
)
def test_stacked_layout_rejects_colliding_axis_or_header_identities(
    rows: list[dict[str, str]],
) -> None:
    with pytest.raises(ValidationError):
        EvidenceEntry.model_validate(
            {
                "metric": {"name": "score"},
                "layout": {
                    "stacked_headers": {
                        "header_label": "Language Model",
                        "header_axis": "model",
                        "rows": rows,
                        "row_axis": "method",
                    }
                },
            }
        )


def test_schema_header_is_residual_while_data_positions_and_default_parse_are_preserved() -> None:
    raw_header = "  | run_id | source | model | score |  "
    text = f"# Runs\n\n## Schema\n{raw_header}\n\n## Results\n| Run | Score |\n|---|---|\n| first | 0.7500 |\n"
    entry = EvidenceEntry.model_validate(
        {
            "metric": {"axis": "column"},
            "layout": {
                "schema_headers": [
                    {"section": "Schema", "columns": ["run_id", "source", "model", "score"]}
                ]
            },
        }
    )
    with pytest.raises(EvidenceTableParseError):
        parse_table_md(text, "runs")
    table = parse_table_md(text, "runs", layout=entry.layout)
    positions = table_cell_positions(text, "runs", layout=entry.layout)
    coordinate = (("Run", "first"), ("column", "Score"), ("section", "Results"))
    assert table.residual_note == raw_header
    assert table.cells[coordinate].raw == "0.7500"
    assert positions[coordinate] == CellPosition(line=9, column=1)
    (block,) = parse_table_blocks(text, "runs", layout=entry.layout)
    assert block.cells == table.cells
    assert block.positions == positions
    plain = "## Results\n| Run | Score |\n|---|---|\n| first | 0.7500 |\n"
    assert parse_table_md(plain, "runs").cells == table.cells


@pytest.mark.parametrize(
    "text",
    [
        "## Elsewhere\n| run_id | score |\n",
        "## Schema\n| score | run_id |\n",
        "## Schema\n| run_id | score |\n| first | 0.75 |\n",
        "## Schema\n| run_id | score |\n|---|---|\n",
    ],
)
def test_schema_header_declaration_cannot_hide_malformed_or_mismatching_blocks(text: str) -> None:
    entry = EvidenceEntry.model_validate(
        {
            "metric": {"name": "score"},
            "layout": {"schema_headers": [{"section": "Schema", "columns": ["run_id", "score"]}]},
        }
    )
    text += "\n## Results\n| Run | Score |\n|---|---|\n| first | 0.75 |\n"
    with pytest.raises(EvidenceTableParseError):
        parse_table_blocks(text, "runs", layout=entry.layout)


@pytest.mark.parametrize(
    "prefix",
    ["", "| Model | A |\n|---|---|\n| Dataset | train |\n| baseline | 1.00 |\n\n"],
)
def test_empty_pipe_block_is_a_structured_refusal_under_a_declared_layout(prefix: str) -> None:
    path = "evidence/tables/malformed.md"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "score"},
                "layout": {
                    "stacked_headers": {
                        "header_label": "Model",
                        "header_axis": "model",
                        "rows": [{"row_label": "Dataset", "axis": "dataset"}],
                        "row_axis": "method",
                    }
                },
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / path
        source.parent.mkdir(parents=True)
        source.write_text(f"{prefix}|\n", encoding="utf-8")
        with pytest.raises(EvidenceMapError) as refusal:
            read_measurements(root, evidence, Labels())
    assert any(problem.reason == "unparseable" for problem in refusal.value.problems)
