"""`read_measurements` turns the evidence files an evidence map lists into measurements.

Every test writes real evidence files into its own temporary ARA directory and
builds the expected measurements from the generated or inline data.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aratest.ara import (
    EvidenceMap,
    EvidenceMapError,
    EvidenceProblemReason,
    Labels,
    read_measurements,
)
from aratest.claims import Spread

_TITLE_LINES = 2  # "# Table" and a blank line precede every generated table


def _write(ara: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = ara / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def _decimal_text(units: int, decimals: int) -> str:
    """`units * 10**-decimals`, printed with exactly `decimals` decimal places."""

    digits = f"{abs(units):0{decimals + 1}d}"
    body = f"{digits[:-decimals]}.{digits[-decimals:]}" if decimals else digits
    return f"-{body}" if units < 0 else body


@dataclass(frozen=True)
class _GeneratedCell:
    """One generated data cell and what the reader must make of it."""

    text: str
    value: float | None  # None: a digit-bearing cell the reader skips
    decimals: int
    approximate: bool
    spread: float | None


@st.composite
def _cells(draw: st.DrawFn) -> _GeneratedCell:
    if draw(st.integers(min_value=0, max_value=5)) == 0:
        numerator = draw(st.integers(min_value=0, max_value=99))
        return _GeneratedCell(f"{numerator} / 100", None, 0, False, None)
    decimals = draw(st.integers(min_value=0, max_value=6))
    units = draw(st.integers(min_value=-(10**7), max_value=10**7))
    marker = draw(st.sampled_from(["", "≈", "~"]))
    value_text = _decimal_text(units, decimals)
    text = f"{marker}{value_text}"
    spread: float | None = None
    if draw(st.booleans()):
        spread_text = _decimal_text(
            draw(st.integers(min_value=0, max_value=10**4)),
            draw(st.integers(min_value=0, max_value=3)),
        )
        text = f"{text} ± {spread_text}"
        spread = float(spread_text)
    return _GeneratedCell(text, float(value_text), decimals, marker != "", spread)


_WORDS = st.text(alphabet="abcdefXYZ", min_size=1, max_size=5)


@st.composite
def _grids(draw: st.DrawFn) -> dict[str, Any]:
    names = draw(st.lists(_WORDS, min_size=4, max_size=4, unique=True))
    key_header, key_target, column_target, at_axis = names
    headers = draw(st.lists(_WORDS, min_size=1, max_size=4, unique=True))
    rows = draw(st.lists(_WORDS, min_size=1, max_size=4, unique=True))
    cells = draw(
        st.lists(
            st.lists(_cells(), min_size=len(headers), max_size=len(headers)),
            min_size=len(rows),
            max_size=len(rows),
        )
    )
    return {
        "directory": draw(st.sampled_from(["tables", "figures", "results"])),
        "key_header": key_header,
        "key_target": key_target,
        "column_target": column_target,
        "at": draw(st.sampled_from([{}, {at_axis: "constant"}])),
        "metric_name": draw(st.none() | _WORDS),
        "headers": headers,
        "rows": rows,
        "cells": cells,
    }


_KINDS = {"tables": "table", "figures": "figure", "results": "run"}


@given(grid=_grids())
def test_every_numeric_cell_round_trips_through_the_map(grid: dict[str, Any]) -> None:
    headers: list[str] = grid["headers"]
    rows: list[str] = grid["rows"]
    cells: list[list[_GeneratedCell]] = grid["cells"]
    metric_name: str | None = grid["metric_name"]
    path = f"evidence/{grid['directory']}/grid.md"
    lines = [
        "# Table",
        "",
        f"| {grid['key_header']} | {' | '.join(headers)} |",
        "|---" * (len(headers) + 1) + "|",
        *(
            f"| {row} | {' | '.join(cell.text for cell in row_cells)} |"
            for row, row_cells in zip(rows, cells, strict=True)
        ),
    ]
    text = "\n".join(lines) + "\n"
    renames = {grid["key_header"]: grid["key_target"]}
    if metric_name is not None:
        renames["column"] = grid["column_target"]
    entry = {
        "metric": {"axis": "column"} if metric_name is None else {"name": metric_name},
        "axes": renames,
        "at": grid["at"],
    }

    expected = []
    for row_index, (row, row_cells) in enumerate(zip(rows, cells, strict=True)):
        for header, cell in zip(headers, row_cells, strict=True):
            if cell.value is None:
                continue
            at = {grid["key_target"]: row, **grid["at"]}
            if metric_name is not None:
                at[grid["column_target"]] = header
            expected.append(
                (
                    header if metric_name is None else metric_name,
                    at,
                    cell.value,
                    float(f"1e-{cell.decimals}"),
                    cell.approximate,
                    None if cell.spread is None else Spread(kind="plus_minus", value=cell.spread),
                    _TITLE_LINES + 3 + row_index,
                    cell.text,
                )
            )

    with TemporaryDirectory() as directory:
        ara = Path(directory)
        _write(ara, {path: text})
        read = read_measurements(ara, EvidenceMap.model_validate({path: entry}), Labels())

    assert [
        (
            m.metric,
            dict(m.at),
            m.value,
            m.precision,
            m.approximate,
            m.spread,
            m.source.line,
            m.source.raw,
        )
        for m in read.measurements.measurements
    ] == expected
    assert {(m.source.kind, m.source.path) for m in read.measurements.measurements} <= {
        (_KINDS[grid["directory"]], path)
    }
    skipped = sum(cell.value is None for row_cells in cells for cell in row_cells)
    assert [(s.path, s.count) for s in read.skipped] == [(path, skipped)]
    assert read.source_digests == {path: hashlib.sha256(text.encode("utf-8")).hexdigest()}


_SECTIONS_WITH_DIFFERENT_KEYS = """\
# Table 3

## CIFAR

| Method | acc | f1 |
|---|---|---|
| SEMA | 91.5 | 0.80 |
| ADAM | 90.1 | 0.79 |

## ImageNet

| Model | acc |
|---|---|
| SEMA | 64.2 |
"""

_SECOND_BLOCK_WITH_AN_EXTRA_COLUMN = """\
# Table 4

| Method | CIFAR AN | CIFAR Avg | IN AN | IN Avg |
|---|---|---|---|---|
| SEMA | 91.4 | 87.0 | 64.5 | 53.3 |

| Method | CIFAR AN | CIFAR Avg | IN AN | IN Avg | Params |
|---|---|---|---|---|---|
| ADAM | 90.6 | 85.6 | 60.2 | 49.2 | 0.5 |
"""


@pytest.mark.parametrize(
    ("text", "entry", "expected"),
    [
        pytest.param(
            _SECTIONS_WITH_DIFFERENT_KEYS,
            {"metric": {"axis": "column"}, "axes": {"section": "dataset"}},
            [
                ("acc", {"Method": "SEMA", "dataset": "CIFAR"}, 91.5, 7),
                ("f1", {"Method": "SEMA", "dataset": "CIFAR"}, 0.80, 7),
                ("acc", {"Method": "ADAM", "dataset": "CIFAR"}, 90.1, 8),
                ("f1", {"Method": "ADAM", "dataset": "CIFAR"}, 0.79, 8),
                ("acc", {"Model": "SEMA", "dataset": "ImageNet"}, 64.2, 14),
            ],
            id="sections-with-different-key-columns",
        ),
        pytest.param(
            _SECOND_BLOCK_WITH_AN_EXTRA_COLUMN,
            {"metric": {"name": "score"}, "axes": {"Method": "method"}},
            [
                ("score", {"method": "SEMA", "group": "CIFAR", "measure": "AN"}, 91.4, 5),
                ("score", {"method": "SEMA", "group": "CIFAR", "measure": "Avg"}, 87.0, 5),
                ("score", {"method": "SEMA", "group": "IN", "measure": "AN"}, 64.5, 5),
                ("score", {"method": "SEMA", "group": "IN", "measure": "Avg"}, 53.3, 5),
                ("score", {"method": "ADAM", "column": "CIFAR AN"}, 90.6, 9),
                ("score", {"method": "ADAM", "column": "CIFAR Avg"}, 85.6, 9),
                ("score", {"method": "ADAM", "column": "IN AN"}, 60.2, 9),
                ("score", {"method": "ADAM", "column": "IN Avg"}, 49.2, 9),
                ("score", {"method": "ADAM", "column": "Params"}, 0.5, 9),
            ],
            id="second-block-with-an-extra-data-column",
        ),
    ],
)
def test_sub_tables_with_different_axes_keep_every_cell_at_its_own_coordinates(
    text: str, entry: dict[str, Any], expected: list[tuple[str, dict[str, str], float, int]]
) -> None:
    path = "evidence/tables/table.md"
    with TemporaryDirectory() as directory:
        ara = Path(directory)
        _write(ara, {path: text})
        read = read_measurements(ara, EvidenceMap.model_validate({path: entry}), Labels())

    assert [
        (m.metric, dict(m.at), m.value, m.source.line) for m in read.measurements.measurements
    ] == expected


def test_labels_merge_spellings_across_files() -> None:
    files = {
        "evidence/tables/main.md": "| Method | Acc. |\n|---|---|\n| SEMA (ours) | 91.4 |\n",
        "evidence/figures/curve.md": "| Model | accuracy |\n|---|---|\n| SEMA | 90.0 |\n",
    }
    evidence = EvidenceMap.model_validate(
        {
            "evidence/tables/main.md": {"metric": {"axis": "column"}, "axes": {"Method": "method"}},
            "evidence/figures/curve.md": {
                "metric": {"axis": "column"},
                "axes": {"Model": "method"},
            },
        }
    )
    labels = Labels.model_validate(
        {"method": {"SEMA (ours)": "SEMA"}, "metric": {"Acc.": "accuracy"}}
    )
    with TemporaryDirectory() as directory:
        ara = Path(directory)
        _write(ara, files)
        read = read_measurements(ara, evidence, labels)

    selected = read.measurements.select("accuracy", {"method": "SEMA"})

    assert sorted((m.source.path, m.value) for m in selected) == [
        ("evidence/figures/curve.md", 90.0),
        ("evidence/tables/main.md", 91.4),
    ]


_TABLE = "| Method | acc |\n|---|---|\n| SEMA | 91.4 |\n| ADAM | 90.6 |\n"
_TWO_KEY_TABLE = (
    "| Method | Model | acc |\n|---|---|---|\n| SEMA | m | 91.4 |\n| SEMA | n | 90.6 |\n"
)
_PATH = "evidence/tables/t.md"


@pytest.mark.parametrize(
    ("text", "entry", "labels", "reason"),
    [
        pytest.param(None, {"metric": {"name": "acc"}}, {}, "missing_file", id="missing-file"),
        pytest.param(
            "# Notes only\n\nNo table here.\n",
            {"metric": {"name": "acc"}},
            {},
            "unparseable",
            id="unparseable-file",
        ),
        pytest.param(
            _TABLE,
            {"metric": {"name": "acc"}, "axes": {"Approach": "method"}},
            {},
            "unknown_axis",
            id="renamed-axis-absent",
        ),
        pytest.param(
            f"## A\n\n{_TABLE}\n## B\n\n| Model | acc |\n|---|---|\n| SEMA | 1.0 |\n",
            {"metric": {"axis": "Method"}},
            {},
            "missing_metric_axis",
            id="metric-axis-absent-from-a-block",
        ),
        pytest.param(
            _TWO_KEY_TABLE,
            {"metric": {"name": "acc"}, "axes": {"Method": "Model"}},
            {},
            "axis_collision",
            id="rename-onto-another-parsed-axis",
        ),
        pytest.param(
            _TABLE,
            {"metric": {"name": "acc"}, "at": {"Method": "SEMA"}},
            {},
            "axis_collision",
            id="at-key-collides-with-a-parsed-axis",
        ),
        pytest.param(
            f"{_TABLE}\n{_TABLE}",
            {"metric": {"name": "acc"}},
            {},
            "duplicate_coordinate",
            id="same-coordinates-twice-in-one-file",
        ),
        pytest.param(
            "| Method | acc |\n|---|---|\n| SEMA | 91.4 |\n| SEMA (ours) | 90.6 |\n",
            {"metric": {"name": "acc"}},
            {"Method": {"SEMA (ours)": "SEMA"}},
            "duplicate_coordinate",
            id="labels-collapse-two-cells",
        ),
    ],
)
def test_map_errors_name_the_reason_and_the_path(
    text: str | None,
    entry: dict[str, Any],
    labels: dict[str, dict[str, str]],
    reason: EvidenceProblemReason,
) -> None:
    good = "evidence/tables/good.md"
    with TemporaryDirectory() as directory:
        ara = Path(directory)
        _write(ara, {good: _TABLE, **({} if text is None else {_PATH: text})})
        evidence = EvidenceMap.model_validate({good: {"metric": {"name": "acc"}}, _PATH: entry})
        with pytest.raises(EvidenceMapError) as raised:
            read_measurements(ara, evidence, Labels.model_validate(labels))

    assert {(problem.path, problem.reason) for problem in raised.value.problems} == {
        (_PATH, reason)
    }


@pytest.mark.parametrize(
    "cell",
    [
        pytest.param("1e400", id="value-overflows"),
        pytest.param("1e-400", id="quantum-underflows"),
        pytest.param("0.0e400", id="quantum-overflows"),
        pytest.param("1e-99999999", id="quantum-beyond-decimal-range"),
        pytest.param("1.0 ± -0.5", id="negative-spread"),
    ],
)
def test_unrepresentable_numbers_are_invalid_not_admitted(cell: str) -> None:
    with TemporaryDirectory() as directory:
        ara = Path(directory)
        _write(ara, {_PATH: f"| Method | acc |\n|---|---|\n| SEMA | {cell} |\n"})
        with pytest.raises(EvidenceMapError) as raised:
            read_measurements(
                ara, EvidenceMap.model_validate({_PATH: {"metric": {"name": "acc"}}}), Labels()
            )

    assert [(p.path, p.reason) for p in raised.value.problems] == [(_PATH, "invalid_number")]


@pytest.mark.parametrize("link", ["file", "directory"])
def test_a_symlink_out_of_the_ara_is_rejected_before_reading(link: str) -> None:
    with TemporaryDirectory() as outside_directory, TemporaryDirectory() as directory:
        outside = Path(outside_directory)
        (outside / "t.md").write_text(_TABLE, encoding="utf-8")
        ara = Path(directory)
        tables = ara / "evidence" / "tables"
        if link == "file":
            tables.mkdir(parents=True)
            (tables / "t.md").symlink_to(outside / "t.md")
        else:
            tables.parent.mkdir(parents=True)
            tables.symlink_to(outside, target_is_directory=True)
        with pytest.raises(EvidenceMapError) as raised:
            read_measurements(
                ara, EvidenceMap.model_validate({_PATH: {"metric": {"name": "acc"}}}), Labels()
            )

    assert [(p.path, p.reason) for p in raised.value.problems] == [(_PATH, "unsafe_path")]


def test_a_symlink_inside_the_ara_is_read() -> None:
    with TemporaryDirectory() as directory:
        ara = Path(directory)
        _write(ara, {"evidence/figures/source.md": _TABLE})
        (ara / "evidence" / "tables").mkdir()
        (ara / _PATH).symlink_to(ara / "evidence" / "figures" / "source.md")
        read = read_measurements(
            ara, EvidenceMap.model_validate({_PATH: {"metric": {"name": "acc"}}}), Labels()
        )

    assert [(m.at["Method"], m.value, m.source.path) for m in read.measurements.measurements] == [
        ("SEMA", 91.4, _PATH),
        ("ADAM", 90.6, _PATH),
    ]


def test_a_measurement_says_whether_its_number_has_a_percent_sign() -> None:
    path = "evidence/tables/t.md"
    table = "# T\n\n| Method | Acc |\n|---|---|\n| A | 93.2% |\n| B | 0.95 |\n| C | 9.1 ± 0.5% |\n"
    entry = {"metric": {"axis": "column"}, "axes": {"Method": "method"}}
    with TemporaryDirectory() as directory:
        ara = Path(directory)
        _write(ara, {path: table})
        read = read_measurements(ara, EvidenceMap.model_validate({path: entry}), Labels())
    found = {m.at["method"]: (m.value, m.percent) for m in read.measurements.measurements}
    assert found == {"A": (93.2, True), "B": (0.95, False), "C": (9.1, True)}
