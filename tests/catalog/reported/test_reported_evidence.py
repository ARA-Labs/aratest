"""`ReportedEvidence` builds one case per declared position, and only resolved operands bind.

Every test writes a real ARA into a temporary directory and reads it with
`AraArtifact`. Grids are generated with whole-number cells, so each pair's
noise gate is 0.5 and a pair is decided exactly when its two cells differ.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from aratest.ara import AraArtifact, check_spec
from aratest.catalog.reported import CONSISTENCY, CellPair
from aratest.claims import (
    BindingError,
    CaseBatch,
    ClaimResult,
    Declaration,
    DomainData,
    Holds,
    Inconclusive,
    NoVerdict,
    Violated,
    bind,
    check,
)
from aratest.generators import NotReportedKind, ReportedEvidence

_CLAIMS = """# Claims

## C01: Ours is best
- **Statement**: Ours beats the other methods across all datasets.
- **Status**: supported
- **Falsification criteria**: Another method wins somewhere.
- **Proof**: [E01]
- **Tags**: comparison
"""

_MAP_ENTRY: dict[str, JsonValue] = {
    "metric": {"name": "acc"},
    "axes": {"Method": "method", "column": "dataset"},
}

type Grid = dict[str, dict[str, str]]
"""Cell text by method, then dataset."""


def _table(grid: Grid) -> str:
    datasets = list(next(iter(grid.values())))
    lines = [
        "# Results",
        "",
        f"| Method | {' | '.join(datasets)} |",
        "|---" * (len(datasets) + 1) + "|",
    ]
    for method, cells in grid.items():
        lines.append(f"| {method} | {' | '.join(cells[dataset] for dataset in datasets)} |")
    return "\n".join(lines) + "\n"


def _load(
    root: Path, tables: Mapping[str, Grid], properties: Sequence[Mapping[str, JsonValue]]
) -> AraArtifact:
    files = {
        "logic/claims.md": _CLAIMS,
        "aratest/spec.yaml": yaml.safe_dump(
            {
                "format_version": 7,
                "evidence": {f"evidence/tables/{name}.md": _MAP_ENTRY for name in tables},
                "claims": [{"claim_id": "C01", "properties": [dict(p) for p in properties]}],
            }
        ),
        **{f"evidence/tables/{name}.md": _table(grid) for name, grid in tables.items()},
    }
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return AraArtifact.load(root)


def _positions(case_ids: Sequence[str]) -> set[str]:
    """Each case ID's positions as a stable, comparable string."""

    return {json.dumps(json.loads(case_id)) for case_id in case_ids}


def _at(**positions: str) -> str:
    return json.dumps(sorted([axis, value] for axis, value in positions.items()))


def _witness_positions(result: ClaimResult) -> set[str]:
    if not isinstance(result.outcome, Violated):
        return set()
    return _positions([witness.case_id for witness in result.outcome.witnesses])


_DATASETS = st.lists(
    st.text(alphabet="ABCDEFGH", min_size=1, max_size=3), min_size=1, max_size=4, unique=True
)
_CELL = st.integers(min_value=0, max_value=4)


@st.composite
def _consistency_grids(draw: st.DrawFn) -> tuple[list[str], dict[str, int], dict[str, int], str]:
    datasets = draw(_DATASETS)
    ours = {dataset: draw(_CELL) for dataset in datasets}
    base = {dataset: draw(_CELL) for dataset in datasets}
    return datasets, ours, base, draw(st.sampled_from(["gt", "ge", "lt", "le"]))


def _holds(left: int, right: int, comparator: str) -> bool:
    return {
        "gt": left > right,
        "ge": left >= right,
        "lt": left < right,
        "le": left <= right,
    }[comparator]


@given(grid=_consistency_grids())
def test_a_resolved_consistency_grid_checks_to_its_expected_outcome(
    grid: tuple[list[str], dict[str, int], dict[str, int], str],
) -> None:
    datasets, ours, base, comparator = grid
    domain: dict[str, JsonValue] = {
        "metric": "acc",
        "treatment": {"method": "Ours"},
        "baseline": {"method": "Base"},
        "comparator": comparator,
        "over": "dataset",
        "in_scope": list(datasets),
    }
    tables = {
        "main": {
            "Ours": {dataset: str(ours[dataset]) for dataset in datasets},
            "Base": {dataset: str(base[dataset]) for dataset in datasets},
        }
    }
    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), tables, [{"kind": "consistency", **domain}])
    (declaration,) = artifact.declarations()

    batch = ReportedEvidence(declaration, artifact).generate()
    result = check(bind(declaration, artifact, case_model=CellPair), batch)

    assert _positions([case.case_id for case in batch.cases]) == {
        _at(dataset=dataset) for dataset in datasets
    }
    assert batch.coverage.complete
    failing = {
        _at(dataset=dataset)
        for dataset in datasets
        if ours[dataset] != base[dataset] and not _holds(ours[dataset], base[dataset], comparator)
    }
    tied = any(ours[dataset] == base[dataset] for dataset in datasets)
    if failing:
        assert isinstance(result.outcome, Violated)
        assert _witness_positions(result) == failing
    elif tied:
        assert result.outcome == Inconclusive()
    else:
        assert result.outcome == Holds()


@st.composite
def _best_grids(draw: st.DrawFn) -> tuple[list[str], dict[str, dict[str, int]]]:
    datasets = draw(_DATASETS)
    methods = [
        "Ours",
        *draw(st.lists(st.sampled_from(["B1", "B2", "B3"]), min_size=1, unique=True)),
    ]
    return datasets, {method: {dataset: draw(_CELL) for dataset in datasets} for method in methods}


@given(grid=_best_grids())
def test_a_resolved_best_baseline_grid_checks_to_its_expected_outcome(
    grid: tuple[list[str], dict[str, dict[str, int]]],
) -> None:
    datasets, values = grid
    domain: dict[str, JsonValue] = {
        "metric": "acc",
        "treatment": {"method": "Ours"},
        "baseline_axis": "method",
        "comparator": "gt",
        "over": "dataset",
        "in_scope": list(datasets),
    }
    tables = {
        "main": {
            method: {dataset: str(value) for dataset, value in cells.items()}
            for method, cells in values.items()
        }
    }
    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), tables, [{"kind": "best_baseline_consistency", **domain}])
    (declaration,) = artifact.declarations()

    batch = ReportedEvidence(declaration, artifact).generate()
    result = check(bind(declaration, artifact, case_model=CellPair), batch)

    baselines = sorted(set(values) - {"Ours"})
    assert _positions([case.case_id for case in batch.cases]) == {
        _at(dataset=dataset, method=baseline) for dataset in datasets for baseline in baselines
    }
    assert batch.coverage.complete
    failing: set[str] = set()
    tied = False
    for dataset in datasets:
        ours = values["Ours"][dataset]
        beating = [b for b in baselines if values[b][dataset] > ours]
        if beating:
            strongest = max(values[b][dataset] for b in beating)
            deciding = min(b for b in beating if values[b][dataset] == strongest)
            failing.add(_at(dataset=dataset, method=deciding))
        tied = tied or any(values[b][dataset] == ours for b in baselines)
    if failing:
        assert isinstance(result.outcome, Violated)
        assert _witness_positions(result) == failing
    elif tied:
        assert result.outcome == Inconclusive()
    else:
        assert result.outcome == Holds()


_CONSISTENCY: dict[str, JsonValue] = {
    "kind": "consistency",
    "metric": "acc",
    "treatment": {"method": "Ours"},
    "baseline": {"method": "Base"},
    "comparator": "gt",
    "over": "dataset",
    "in_scope": ["A", "B"],
}
_TABLE: Grid = {"Ours": {"A": "80", "B": "60"}, "Base": {"A": "70", "B": "70"}}


@pytest.mark.parametrize("removed", ["Ours", "Base"])
def test_a_removed_measurement_leaves_coverage_incomplete_and_does_not_bind(removed: str) -> None:
    table = {method: dict(cells) for method, cells in _TABLE.items()}
    table[removed]["B"] = "—"
    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), {"main": table}, [_CONSISTENCY])
    (declaration,) = artifact.declarations()

    batch = ReportedEvidence(declaration, artifact).generate()
    resolution = CONSISTENCY.resolve(
        CONSISTENCY.domain_model.model_validate(declaration.domain.model_dump()),
        artifact.measurements(),
    )

    assert (batch.coverage.complete, batch.coverage.expected, batch.coverage.obtained) == (
        False,
        2,
        1,
    )
    assert [(problem.reason, problem.role, problem.at) for problem in resolution.problems] == [
        (
            "no_measurement",
            "treatment" if removed == "Ours" else "baseline",
            {"method": removed, "dataset": "B"},
        )
    ]
    with pytest.raises(BindingError) as raised:
        bind(declaration, artifact, case_model=CellPair)
    assert raised.value.no_verdict.reason == "missing_evidence"


def test_an_incomplete_batch_gives_no_verdict_even_when_its_cases_violate() -> None:
    with TemporaryDirectory() as directory:
        complete = _load(Path(directory), {"main": _TABLE}, [_CONSISTENCY])
    removed = {method: dict(cells) for method, cells in _TABLE.items()}
    removed["Ours"]["A"] = "—"
    with TemporaryDirectory() as directory:
        partial = _load(Path(directory), {"main": removed}, [_CONSISTENCY])
    (declaration,) = complete.declarations()
    claim = bind(declaration, complete, case_model=CellPair)

    batch = ReportedEvidence(declaration, partial).generate()
    result = check(claim, batch)

    assert [json.loads(case.case_id) for case in batch.cases] == [[["dataset", "B"]]]
    assert isinstance(result.outcome, NoVerdict)
    assert result.outcome.reason == "incomplete_coverage"
    assert isinstance(
        check(claim, ReportedEvidence(declaration, complete).generate()).outcome, Violated
    )


def test_check_spec_reports_reported_properties_that_do_not_bind() -> None:
    def consistency(**changes: JsonValue) -> dict[str, JsonValue]:
        return {**_CONSISTENCY, **changes}

    best: dict[str, JsonValue] = {
        "kind": "best_baseline_consistency",
        "metric": "acc",
        "treatment": {"method": "Ours"},
        "baseline_axis": "method",
        "comparator": "gt",
        "over": "dataset",
        "in_scope": ["A", "B"],
    }
    properties: list[dict[str, JsonValue]] = [
        consistency(),
        {**best, "exclude": ["Dup"]},
        consistency(where={"method": "Ours"}),
        consistency(in_scope=["A", "Z"]),
        consistency(treatment={"method": "Dup"}),
        {**best, "exclude": ["Base", "Dup"]},
        {key: value for key, value in consistency().items() if key != "comparator"},
        consistency(baseline={"method": "Ours"}),
        consistency(in_scope=["A", "A"]),
        consistency(min_pass=3),
        consistency(comparator="ratio_ge"),
        consistency(comparator="gt", ratio=2.0),
        {**best, "group_overrides": {"R18": {"in_scope": ["A"]}}},
        {**best, "where": {"method": "Ours"}},
    ]
    tables = {
        "main": {**_TABLE, "Dup": {"A": "50", "B": "50"}},
        "copy": {"Dup": {"A": "51", "B": "51"}},
    }
    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), tables, properties)

    problems = [(problem.property_index, problem.reason) for problem in check_spec(artifact)]

    assert problems == [
        (2, "invalid_domain"),
        (3, "missing_evidence"),
        (4, "missing_evidence"),
        (5, "missing_evidence"),
        *((index, "invalid_domain") for index in range(6, 14)),
    ]


def test_a_kind_that_is_not_reported_cannot_generate_reported_cases() -> None:
    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), {"main": _TABLE}, [_CONSISTENCY])

    for kind in ("monotone_in_compute", "generalization"):
        declaration = Declaration(claim_id="C01", kind=kind, domain=DomainData({}))
        with pytest.raises(NotReportedKind):
            ReportedEvidence(declaration, artifact).generate()


def test_best_baseline_cohort_spans_every_file_with_the_metric() -> None:
    domain: dict[str, Any] = {
        "kind": "best_baseline_consistency",
        "metric": "acc",
        "treatment": {"method": "Ours"},
        "baseline_axis": "method",
        "comparator": "gt",
        "over": "dataset",
        "in_scope": ["A"],
    }
    tables = {"main": {"Ours": {"A": "80"}, "Base": {"A": "70"}}, "more": {"Late": {"A": "90"}}}
    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), tables, [domain])
    (declaration,) = artifact.declarations()

    batch: CaseBatch[CellPair] = ReportedEvidence(declaration, artifact).generate()
    result = check(bind(declaration, artifact, case_model=CellPair), batch)

    assert _witness_positions(result) == {_at(dataset="A", method="Late")}
