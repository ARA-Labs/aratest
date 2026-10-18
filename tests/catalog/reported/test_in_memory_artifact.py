"""A reported claim checks and replays against an artifact built in memory.

`InMemoryArtifact` takes the place of an ARA directory: its claims and
measurements reach `ReportedEvidence`, `bind`, and `check` through the same
path, and the record replays without the artifact.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from pydantic import ValidationError

from aratest import InMemoryArtifact
from aratest.ara import check_spec
from aratest.catalog.reported import (
    BEST_BASELINE_CONSISTENCY,
    COMPARATIVE,
    COMPOUND_CONSISTENCY,
    CONSISTENCY,
    NUMERIC_CONSTRAINT,
    REPORTED_COUNT,
    CellPair,
)
from aratest.claims import (
    BindingError,
    CaseBatch,
    Declaration,
    Holds,
    Measurement,
    MeasurementSet,
    MemoryClaim,
    NoVerdict,
    RelationRegistry,
    SourceRef,
    UnknownClaim,
    Violated,
    bind,
    check,
)
from aratest.generators import ReportedEvidence
from aratest.records import load_record, replay, save_record

_REGISTRY = RelationRegistry([CONSISTENCY])

_DECLARATION = Declaration(
    claim_id="C01",
    kind="consistency",
    domain={
        "metric": "accuracy",
        "over": "dataset",
        "in_scope": ["A", "B"],
        "treatment": {"method": "adam"},
        "baseline": {"method": "sgd"},
        "comparator": "gt",
    },
)

_CLAIMS = (MemoryClaim(claim_id="C01", statement="Adam beats SGD on every dataset."),)


def _accuracy(method: str, dataset: str, raw: str) -> Measurement:
    return Measurement(
        metric="accuracy",
        at={"method": method, "dataset": dataset},
        value=float(raw),
        precision=0.1,
        source=SourceRef(kind="table", path="results.md", line=1, raw=raw),
    )


def _artifact(sgd_on_b: str | None) -> InMemoryArtifact:
    measurements = [_accuracy("adam", "A", "91.2"), _accuracy("sgd", "A", "89.0")]
    measurements.append(_accuracy("adam", "B", "84.1"))
    if sgd_on_b is not None:
        measurements.append(_accuracy("sgd", "B", sgd_on_b))
    return InMemoryArtifact(
        claims=_CLAIMS, reported=MeasurementSet(measurements=tuple(measurements))
    )


@pytest.mark.parametrize(
    ("sgd_on_b", "witnesses"),
    [("80.0", None), ("86.3", ['[["dataset","B"]]'])],
)
def test_an_in_memory_reported_claim_checks_and_replays_without_the_artifact(
    sgd_on_b: str, witnesses: list[str] | None
) -> None:
    artifact = _artifact(sgd_on_b)
    batch = ReportedEvidence(_DECLARATION, artifact, relations=_REGISTRY).generate()
    result = check(bind(_DECLARATION, artifact, relations=_REGISTRY), batch)

    assert batch.coverage.complete
    if witnesses is None:
        assert isinstance(result.outcome, Holds)
    else:
        assert isinstance(result.outcome, Violated)
        assert [witness.case_id for witness in result.outcome.witnesses] == witnesses
    with TemporaryDirectory() as directory:
        path = Path(directory) / "record.json"
        save_record(result.record, path)
        report = replay(load_record(path), relations=_REGISTRY)
    assert [entry.matches and not entry.drift for entry in report.entries] == [True]


def test_missing_in_memory_evidence_is_incomplete_and_refused() -> None:
    artifact = _artifact(None)

    batch = ReportedEvidence(_DECLARATION, artifact, relations=_REGISTRY).generate()
    with pytest.raises(BindingError) as raised:
        bind(_DECLARATION, artifact, relations=_REGISTRY)

    assert not batch.coverage.complete
    assert raised.value.no_verdict.reason == "missing_evidence"


def test_claims_are_distinct_and_an_unknown_claim_is_refused() -> None:
    with pytest.raises(ValidationError):
        InMemoryArtifact(claims=(*_CLAIMS, *_CLAIMS))
    with pytest.raises(UnknownClaim):
        InMemoryArtifact(claims=_CLAIMS).claim("C02")


def test_an_empty_batch_of_cases_checks_to_no_verdict() -> None:
    claim = bind(_DECLARATION, _artifact("80.0"), case_model=CellPair, relations=_REGISTRY)

    result = check(claim, CaseBatch.of(CellPair, []))

    assert result.outcome == NoVerdict(reason="no_cases")
    assert not result.passed


class _UnmeasuredArtifact:
    """An artifact with claims and declarations that reports no numbers."""

    def __init__(self, declaration: Declaration) -> None:
        self._declaration = declaration

    @property
    def revision(self) -> str:
        return "r1"

    def claim(self, claim_id: str) -> MemoryClaim:
        return InMemoryArtifact(claims=_CLAIMS).claim(claim_id)

    def declarations(self) -> tuple[Declaration, ...]:
        return (self._declaration,)


_SELECTOR = {"metric": "accuracy", "at": {"method": "adam", "dataset": "A"}}
_REPORTED_DOMAINS = {
    "consistency": _DECLARATION.domain.model_dump(mode="json"),
    "comparative": {
        "metric": "accuracy",
        "subject": {"method": "adam"},
        "reference": {"method": "sgd"},
        "over": "dataset",
        "in_scope": ["A", "B"],
        "comparator": "gt",
    },
    "compound_consistency": {
        "metric": "accuracy",
        "treatment": {"method": "adam"},
        "baseline": {"method": "sgd"},
        "group": "backbone",
        "groups": ["R18"],
        "over": "dataset",
        "in_scope": ["A", "B"],
        "id_value": "ID",
        "id_comparator": "ge",
        "id_tolerance": 0.5,
        "comparator": "gt",
    },
    "best_baseline_consistency": {
        "metric": "accuracy",
        "treatment": {"method": "adam"},
        "baseline_axis": "method",
        "group": "backbone",
        "groups": ["R18"],
        "over": "dataset",
        "in_scope": ["A", "B"],
        "comparator": "gt",
    },
    "numeric_constraint": {
        "unit": "accuracy",
        "members": [
            {
                "member_id": "adam/A",
                "left": {"operation": "value", "operands": [{"subject": _SELECTOR}]},
            }
        ],
        "predicate": {"mode": "bound", "comparator": "le", "threshold": 100},
    },
    "reported_count": {
        "members": [{"member_id": "adam/A", "selector": _SELECTOR, "denominator": 25}],
        "predicate": {"comparator": "eq", "target": 0},
    },
}
_ALL_REPORTED = RelationRegistry(
    [
        BEST_BASELINE_CONSISTENCY,
        COMPARATIVE,
        COMPOUND_CONSISTENCY,
        CONSISTENCY,
        NUMERIC_CONSTRAINT,
        REPORTED_COUNT,
    ]
)


@pytest.mark.parametrize("kind", sorted(_REPORTED_DOMAINS))
def test_an_artifact_that_reports_no_numbers_is_refused_as_missing_evidence(kind: str) -> None:
    declaration = Declaration(claim_id="C01", kind=kind, domain=_REPORTED_DOMAINS[kind])
    artifact = _UnmeasuredArtifact(declaration)

    with pytest.raises(BindingError) as raised:
        bind(declaration, artifact, relations=_ALL_REPORTED)
    problems = check_spec(artifact, relations=_ALL_REPORTED)

    assert raised.value.no_verdict.reason == "missing_evidence"
    assert [problem.reason for problem in problems] == ["missing_evidence"]
