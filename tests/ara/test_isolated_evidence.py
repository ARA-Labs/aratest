"""An ARA loaded without its invalid evidence entries never decides a property wrongly.

`evidence/tables/second.md` has an invalid entry. Whatever it would report
once corrected, a property that is decided without it must get the same
verdict with it.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from aratest import Declaration, bind, check
from aratest.ara import AraArtifact, EvidenceMapError
from aratest.claims import BindingError, MissingEvidence, NoVerdict, Outcome
from aratest.generators import ReportedEvidence

type Json = dict[str, JsonValue]

_FIRST = "evidence/tables/first.md"
_SECOND = "evidence/tables/second.md"
_CLAIMS = """## C01: Ours is best
- **Statement**: Ours beats every baseline.
- **Status**: supported
- **Falsification criteria**: It does not.
- **Proof**: [E01]
- **Tags**: comparison
"""
_METRICS = ("acc", "f1")
_ENTRY: Json = {"metric": {"axis": "column"}, "axes": {"Method": "method"}}
_AXES: Json = {"Method": "method"}
# Each entry is invalid for the second table, whose axes are `Method` and `column`.
_INVALID_ENTRIES: dict[str, Json] = {
    "wrong-metric-axis": {"metric": {"axis": "Metric"}, "axes": _AXES},
    "wrong-renamed-axis": {"metric": {"axis": "column"}, "axes": {"Model": "method"}},
    "wrong-metric-name": {"metric": {"name": "score"}, "axes": {"Model": "method"}},
    "unmatched-projection": {
        **_ENTRY,
        "projections": [
            {
                "where": {"Method": "absent"},
                "metric": "speedup",
                "at": {},
                "source": {"kind": "qualified_scalar"},
            }
        ],
    },
    "unparseable-layout": {
        **_ENTRY,
        "layout": {
            "stacked_headers": {
                "header_label": "Absent",
                "header_axis": "model",
                "rows": [{"row_label": "Dataset", "axis": "dataset"}],
                "row_axis": "method",
            }
        },
    },
}


def _table(rows: dict[str, tuple[int, ...]], metrics: tuple[str, ...]) -> str:
    lines = [f"| Method | {' | '.join(metrics)} |", f"|---|{'---|' * len(metrics)}"]
    lines += [f"| {name} | {' | '.join(map(str, values))} |" for name, values in rows.items()]
    return "\n".join(lines) + "\n"


def _best(metric: str) -> Declaration:
    """Ours beats every other method the evidence reports for `metric`."""

    return Declaration(
        claim_id="C01",
        kind="best_baseline_consistency",
        domain={
            "metric": metric,
            "comparator": "gt",
            "treatment": {"method": "Ours"},
            "baseline_axis": "method",
            "over": "suite",
            "in_scope": ["all"],
        },
    )


def _pair(metric: str) -> Declaration:
    """Ours beats the one method Base, whose number must be unambiguous."""

    return Declaration(
        claim_id="C01",
        kind="consistency",
        domain={
            "metric": metric,
            "comparator": "gt",
            "treatment": {"method": "Ours"},
            "baseline": {"method": "Base"},
            "over": "suite",
            "in_scope": ["all"],
        },
    )


def _load(root: Path, first: str, second: str, entry: Json, labels: Json) -> AraArtifact:
    at: Json = {"suite": "all"}
    spec = {
        "format_version": 7,
        "evidence": {
            _FIRST: {**_ENTRY, "at": at},
            _SECOND: {**entry, "at": at},
        },
        "labels": labels,
    }
    files = {
        "logic/claims.md": _CLAIMS,
        "aratest/spec.yaml": yaml.safe_dump(spec),
        _FIRST: first,
        _SECOND: second,
    }
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return AraArtifact.load(root, isolate_problems=True)


def _outcome(artifact: AraArtifact, declaration: Declaration) -> Outcome:
    view = artifact.for_property(declaration)
    try:
        bound = bind(declaration, view)
    except BindingError as err:
        return err.no_verdict
    return check(bound, ReportedEvidence(declaration, view).generate()).outcome


_VALUES = st.tuples(st.integers(10, 14), st.integers(10, 14))


@given(
    invalid=st.sampled_from(list(_INVALID_ENTRIES.values())),
    declaration=st.sampled_from([make(metric) for make in (_best, _pair) for metric in _METRICS]),
    ours=_VALUES,
    base=_VALUES,
    second=st.dictionaries(st.sampled_from(["Base", "Other"]), _VALUES, min_size=1),
    second_metrics=st.permutations(["acc", "f1", "Accuracy", "loss"]).map(lambda names: names[:2]),
)
def test_a_property_decided_without_an_invalid_entry_keeps_its_verdict_once_it_is_corrected(
    invalid: Json,
    declaration: Declaration,
    ours: tuple[int, int],
    base: tuple[int, int],
    second: dict[str, tuple[int, ...]],
    second_metrics: list[str],
) -> None:
    labels: Json = {"metric": {"Accuracy": "acc"}}
    first_table = _table({"Ours": ours, "Base": base}, _METRICS)
    second_table = _table(second, tuple(second_metrics))
    if {"acc", "Accuracy"} <= set(second_metrics):
        return  # the corrected file would report one metric twice
    with TemporaryDirectory() as directory:
        isolated = _load(Path(directory), first_table, second_table, invalid, labels)
        corrected = _load(Path(directory), first_table, second_table, _ENTRY, labels)

    assert isolated.evidence_problems
    assert not corrected.evidence_problems
    outcome = _outcome(isolated, declaration)
    if not isinstance(outcome, NoVerdict):
        assert outcome == _outcome(corrected, declaration)


@pytest.mark.parametrize(
    ("entry", "second_exists", "decided"),
    [
        # The table can only supply `loss`; the entry names no other metric.
        (_INVALID_ENTRIES["wrong-metric-axis"], True, True),
        # The file is missing, so a metric read from it could be any metric ...
        (_ENTRY, False, False),
        # ... unless the entry names its metric.
        ({"metric": {"name": "loss"}}, False, True),
        ({"metric": {"name": "acc"}}, False, False),
    ],
)
def test_an_invalid_entry_blocks_exactly_the_metrics_it_could_supply(
    entry: Json, second_exists: bool, decided: bool
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        first = _table({"Ours": (14, 14), "Base": (10, 10)}, _METRICS)
        _load(root, first, _table({"Other": (12,)}, ("loss",)), entry, {})
        if not second_exists:
            (root / _SECOND).unlink()
        artifact = AraArtifact.load(root, isolate_problems=True)
        with pytest.raises(EvidenceMapError) as strict:
            AraArtifact.load(root)

    assert strict.value.problems == artifact.evidence_problems
    assert isinstance(_outcome(artifact, _best("acc")), NoVerdict) is not decided
    with pytest.raises(MissingEvidence):
        artifact.measurements()


def test_a_property_that_names_no_readable_metric_is_blocked_by_every_invalid_entry() -> None:
    with TemporaryDirectory() as directory:
        artifact = _load(
            Path(directory),
            _table({"Ours": (14, 14)}, _METRICS),
            _table({"Other": (12,)}, ("loss",)),
            _INVALID_ENTRIES["wrong-metric-axis"],
            {},
        )

    implicit = Declaration(claim_id="C01", kind="third_party", domain={"subject": "Ours"})
    with pytest.raises(MissingEvidence):
        artifact.for_property(implicit).measurements()
