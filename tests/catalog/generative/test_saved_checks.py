"""Generative claims declared in an ARA, checked, saved, and replayed without the ARA.

Each relation is bound from a real `spec.yaml` v7 declaration through
`bind`, checked on a complete inline batch with `check`, and the five
records are merged into one file. After the ARA directory is gone, replay
recomputes every check from the record alone and reproduces its outcome,
witnesses, and statistic.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from aratest.ara import AraArtifact
from aratest.catalog.cases import ControlRuns, NullBatch, Run, RunBatch, RunPair, UnitPair
from aratest.catalog.generative import (
    DIFFERENTIAL,
    EQUIVALENCE,
    INVARIANT,
    MONOTONIC,
    THRESHOLD,
)
from aratest.claims import (
    Case,
    CaseBatch,
    ClaimResult,
    Coverage,
    Declaration,
    DeclarationError,
    DomainData,
    Pending,
    RelationRegistry,
    Unclassified,
    bind,
    check,
    schema_ref_of,
)
from aratest.records import load_record, merge_records, replay, save_record

_RELATIONS = RelationRegistry((INVARIANT, MONOTONIC, THRESHOLD, DIFFERENTIAL, EQUIVALENCE))


def _claims_md(claim_ids: list[str]) -> str:
    lines = ["# Claims", ""]
    for claim_id in claim_ids:
        lines += [
            f"## {claim_id}: claim {claim_id}",
            f"- **Statement**: The statement of {claim_id}.",
            "- **Status**: supported",
            "- **Falsification criteria**: The experiment disagrees.",
            "- **Proof**: [E01]",
            "- **Tags**: generative",
            "",
        ]
    return "\n".join(lines)


_POWER = {"rule": "value_within", "control_id": "power", "band": {"lower": 0.13}}

_PROPERTIES: dict[str, dict[str, Any]] = {
    "C01": {"kind": "invariant", "metric": "acc", "statistic": "mean", "band": {"lower": 0.6}},
    "C02": {
        "kind": "monotonic",
        "metric": "acc",
        "axis": "budget",
        "direction": "non_decreasing",
        "tolerance": 0.125,
        "include_reference": False,
    },
    "C03": {
        "kind": "threshold",
        "metric": "rate",
        "null_factor": "labels",
        "null_level": "permuted",
        "quantifier": "each",
        "band": {"lower": 0.02, "upper": 0.085},
        "controls": [_POWER],
    },
    "C04": {
        "kind": "differential",
        "metric": "acc",
        "factor": "optimizer",
        "baseline_value": "sgd",
        "substituted_value": "adam",
        "direction": "increase",
        "min_effect": 0.1,
    },
    "C05": {
        "kind": "equivalence",
        "metric": "rejected",
        "factor": "optimizer",
        "baseline_value": "sgd",
        "substituted_value": "adam",
        "margin": 0.7,
    },
}


def _run(run_id: str, value: float, **fields: Any) -> Run:
    return Run(run_id=run_id, value=value, **fields)


def _run_batch(values: list[float]) -> RunBatch:
    return RunBatch(
        metric="acc",
        reference=(_run("ref", values[0]),),
        treatment=tuple(
            _run(f"t{index}", value, repetition=0, setting={"budget": index})
            for index, value in enumerate(values[1:], 1)
        ),
    )


def _run_pair(metric: str, base: float, sub: float, samples: tuple[float, float]) -> RunPair:
    ids = ("s0", "s1")
    return RunPair(
        metric=metric,
        factor="optimizer",
        baseline_value="sgd",
        substituted_value="adam",
        pairs=(
            UnitPair(
                unit="u",
                baseline=_run(
                    "b",
                    base,
                    unit="u",
                    setting={"optimizer": "sgd"},
                    samples=samples,
                    sample_ids=ids,
                ),
                substituted=_run(
                    "s",
                    sub,
                    unit="u",
                    setting={"optimizer": "adam"},
                    samples=samples,
                    sample_ids=ids,
                ),
            ),
        ),
    )


def _null_batch(rate: float) -> NullBatch:
    return NullBatch(
        metric="rate",
        null_factor="labels",
        null_level="permuted",
        null_runs=(_run("null", rate, setting={"labels": "permuted"}),),
        controls=(ControlRuns(control_id="power", runs=(_run("power", 0.5),)),),
    )


_CASES: dict[str, list[BaseModel]] = {
    "C01": [_run_batch([0.5, 0.625]), _run_batch([0.75, 0.75])],
    "C02": [_run_batch([0.0, 0.5, 0.75]), _run_batch([0.0, 0.75, 0.0])],
    "C03": [_null_batch(0.05), _null_batch(0.1)],
    "C04": [_run_pair("acc", 0.5, 0.75, (1.0, 0.0)), _run_pair("acc", 0.5, 0.5, (1.0, 0.0))],
    "C05": [
        _run_pair("rejected", 0.5, 0.5, (1.0, 0.0)),
        _run_pair("rejected", 0.5, 0.5, (0.0, 0.0)),
    ],
}


def _batch(case_model: type[BaseModel], values: list[BaseModel], *, complete: bool) -> Any:
    cases = tuple(
        Case[case_model](case_id=f"case-{index}", value=value)  # type: ignore[valid-type]
        for index, value in enumerate(values)
    )
    coverage = (
        Coverage(expected=len(cases), obtained=len(cases), complete=True)
        if complete
        else Coverage(
            expected=len(cases) + 1,
            obtained=len(cases),
            complete=False,
            reasons=("a run timed out",),
        )
    )
    return CaseBatch[case_model](  # type: ignore[valid-type]
        schema_ref=schema_ref_of(case_model), cases=cases, coverage=coverage
    )


def _write_ara(root: Path) -> None:
    (root / "logic").mkdir(parents=True)
    (root / "logic" / "claims.md").write_text(_claims_md(sorted(_PROPERTIES)), encoding="utf-8")
    (root / "aratest").mkdir()
    spec = {
        "format_version": 7,
        "evidence": {},
        "claims": [
            {"claim_id": claim_id, "properties": [prop]}
            for claim_id, prop in sorted(_PROPERTIES.items())
        ],
    }
    (root / "aratest" / "spec.yaml").write_text(yaml.safe_dump(spec), encoding="utf-8")


def _check_all(*, complete: bool, name_case_model: bool = True) -> list[ClaimResult]:
    with TemporaryDirectory() as directory:
        root = Path(directory) / "ara"
        _write_ara(root)
        artifact = AraArtifact.load(root)
        results = []
        for declaration in artifact.declarations():
            relation = _RELATIONS.route(declaration.kind)
            assert not isinstance(relation, Pending | Unclassified)
            claim = (
                bind(declaration, artifact, case_model=relation.case_model, relations=_RELATIONS)
                if name_case_model
                else bind(declaration, artifact, relations=_RELATIONS)
            )
            batch = _batch(relation.case_model, _CASES[declaration.claim_id], complete=complete)
            results.append(check(claim, batch))
        return results


def test_saved_generative_checks_replay_to_identical_results_without_the_ara() -> None:
    results = _check_all(complete=True)  # the ARA is deleted on return
    outcomes = {result.claim_id: type(result.outcome).__name__ for result in results}
    assert outcomes == {
        "C01": "Holds",
        "C02": "Violated",
        "C03": "Violated",
        "C04": "Holds",
        "C05": "Holds",
    }

    with TemporaryDirectory() as directory:
        path = Path(directory) / "checks.json"
        save_record(merge_records(*(result.record for result in results)), path)
        report = replay(load_record(path), relations=_RELATIONS)

    def identity(result: ClaimResult) -> tuple[object, ...]:
        return (result.claim_id, result.outcome, result.refinement, result.statistic, result.note)

    assert [identity(entry.recomputed) for entry in report.entries] == list(map(identity, results))
    assert report.mismatched == ()
    assert all(not entry.drift for entry in report.entries)


@pytest.mark.parametrize("complete", [True, False])
def test_binding_without_a_case_model_checks_as_binding_with_the_relations_own(
    complete: bool,
) -> None:
    assert _check_all(complete=complete, name_case_model=False) == _check_all(complete=complete)


def test_binding_refuses_an_invalid_generative_domain() -> None:
    without_band = Declaration(
        claim_id="C01",
        kind="invariant",
        domain=DomainData({"metric": "acc", "statistic": "mean"}),
    )

    with TemporaryDirectory() as directory:
        root = Path(directory) / "ara"
        _write_ara(root)
        artifact = AraArtifact.load(root)
        with pytest.raises(DeclarationError):
            bind(without_band, artifact, case_model=RunBatch, relations=_RELATIONS)
