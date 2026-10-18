"""Run identity and cross-arm pairing in the catalog case models, read from real reports.

Each test writes an agent-style report holding one case and reads it with
`load_cases`. A case whose runs cannot be identified or paired without
guessing is refused, naming the case; equal-valued runs of different
identity stay distinct observations.
"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from pydantic import BaseModel

from aratest.catalog.cases import NullBatch, RunBatch, RunPair
from aratest.claims import CaseBatch, schema_ref_of
from aratest.experiments import ReportSchemaMismatch, load_cases

type Payload = dict[str, Any]


def _load[C: BaseModel](case_model: type[C], value: Payload) -> CaseBatch[C]:
    """Write a complete one-case report holding `value` and read it as `case_model`."""

    report = {
        "format_version": "1",
        "status": "complete",
        "batch": {
            "schema_ref": schema_ref_of(case_model).model_dump(),
            "cases": [{"case_id": "case-1", "value": value}],
            "coverage": {"expected": 1, "obtained": 1, "complete": True},
        },
    }
    with TemporaryDirectory() as directory:
        path = Path(directory) / "report.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        return load_cases(path, case_model)


def _run(run_id: str, **fields: Any) -> Payload:
    return {"run_id": run_id, "value": 0.9, **fields}


def _run_batch(**fields: Any) -> Payload:
    return {
        "metric": "accuracy",
        "reference": [_run("ref-0", repetition=0), _run("ref-1", repetition=1)],
        "treatment": [
            _run("seed-43", repetition=0, setting={"seed": 43}),
            _run("seed-44", repetition=0, setting={"seed": 44}),
        ],
        **fields,
    }


def _arm(run_id: str, unit: Any, lr: Any, **fields: Any) -> Payload:
    return _run(run_id, unit=unit, setting={"lr": lr}, **fields)


def _run_pair(*, baseline: Any = 0.1, substituted: Any = 0.01, **fields: Any) -> Payload:
    return {
        "metric": "loss",
        "factor": "lr",
        "baseline_value": baseline,
        "substituted_value": substituted,
        "pairs": [
            {
                "unit": seed,
                "baseline": _arm(f"base-{seed}", seed, baseline),
                "substituted": _arm(f"sub-{seed}", seed, substituted),
            }
            for seed in (1, 2)
        ],
        **fields,
    }


def _null_batch(**fields: Any) -> Payload:
    return {
        "metric": "rejection_rate",
        "null_factor": "permutation",
        "null_level": True,
        "null_runs": [_run("null-0"), _run("null-1", repetition=1)],
        "controls": [{"control_id": "planted-effect", "runs": [_run("planted-0")]}],
        **fields,
    }


def _sampled(run: Payload, ids: list[str]) -> Payload:
    return {**run, "samples": [1.0] * len(ids), "sample_ids": ids}


def _pair(index: int, payload: Payload, **arms: Payload) -> Payload:
    pairs = list(payload["pairs"])
    pairs[index] = {**pairs[index], **arms}
    return {**payload, "pairs": pairs}


_BASE = _run_pair()

_AMBIGUOUS: list[tuple[str, type[BaseModel], Payload]] = [
    ("a run ID shared by two arms", RunBatch, _run_batch(treatment=[_run("ref-0", setting={"seed": 43})])),
    ("a run ID shared with a control", RunBatch, _run_batch(controls=[{"control_id": "c", "runs": [_run("seed-43")]}])),
    ("two reference runs for one repetition", RunBatch, _run_batch(reference=[_run("ref-0"), _run("ref-1")])),
    ("two treatment runs for one slot", RunBatch, _run_batch(treatment=[_run("a", setting={"seed": 43}), _run("b", setting={"seed": 43})])),
    ("two controls with one ID", RunBatch, _run_batch(controls=[{"control_id": "c", "runs": [_run("c1")]}, {"control_id": "c", "runs": [_run("c2")]}])),
    ("a run with a value and an error", RunBatch, _run_batch(reference=[_run("ref-0", error="oom")])),
    ("a run with neither value nor error", RunBatch, _run_batch(reference=[{"run_id": "ref-0"}])),
    ("a failed run with samples", RunBatch, _run_batch(reference=[{"run_id": "ref-0", "error": "oom", "samples": [1.0], "sample_ids": ["k"]}])),
    ("samples without sample IDs", RunBatch, _run_batch(reference=[_run("ref-0", samples=[1.0, 0.0])])),
    ("a repeated sample ID", RunBatch, _run_batch(reference=[_sampled(_run("ref-0"), ["k", "k"])])),
    ("a malformed evidence digest", RunBatch, _run_batch(reference=[_run("ref-0", evidence_digest="abc")])),
    ("an empty treatment arm", RunBatch, _run_batch(treatment=[])),
    ("a unit paired twice", RunPair, _pair(1, _BASE, unit=1, baseline=_arm("b", 1, 0.1), substituted=_arm("s", 1, 0.01))),
    ("an arm of another unit", RunPair, _pair(0, _BASE, substituted=_arm("sub-1", 2, 0.01))),
    ("an arm of another repetition", RunPair, _pair(0, _BASE, substituted=_arm("sub-1", 1, 0.01, repetition=1))),
    ("an arm without the factor", RunPair, _pair(0, _BASE, substituted=_run("sub-1", unit=1))),
    ("an arm at the wrong level", RunPair, _pair(0, _BASE, substituted=_arm("sub-1", 1, 0.1))),
    ("a boolean unit for an integer pair unit", RunPair, _pair(0, _BASE, baseline=_arm("base-1", True, 0.1))),
    ("unequal sample-ID sequences", RunPair, _pair(0, _BASE, baseline=_sampled(_arm("base-1", 1, 0.1), ["a", "b"]), substituted=_sampled(_arm("sub-1", 1, 0.01), ["b", "a"]))),
    ("sample IDs on one arm only", RunPair, _pair(0, _BASE, baseline=_sampled(_arm("base-1", 1, 0.1), ["a"]))),
    ("a substitution by an equal number", RunPair, _run_pair(baseline=1, substituted=1.0)),
    ("a null batch without a control", NullBatch, _null_batch(controls=[])),
    ("a run ID shared by a null run and a control", NullBatch, _null_batch(controls=[{"control_id": "c", "runs": [_run("null-0")]}])),
]  # fmt: skip


@pytest.mark.parametrize(
    ("case_model", "value"),
    [(model, value) for _, model, value in _AMBIGUOUS],
    ids=[name for name, _, _ in _AMBIGUOUS],
)
def test_a_case_that_cannot_be_identified_or_paired_is_refused(
    case_model: type[BaseModel], value: Payload
) -> None:
    with pytest.raises(ReportSchemaMismatch) as raised:
        _load(case_model, value)

    assert raised.value.case_id == "case-1"


_ACCEPTED: list[tuple[str, type[BaseModel], Payload]] = [
    ("treatment settings sharing a reference run", RunBatch, _run_batch()),
    ("a failed run keeping its slot", RunBatch, _run_batch(treatment=[{"run_id": "t", "error": "oom"}])),
    ("aligned samples on both arms", RunPair, _pair(0, _BASE, baseline=_sampled(_arm("base-1", 1, 0.1), ["a", "b"]), substituted=_sampled(_arm("sub-1", 1, 0.01), ["a", "b"]))),
    ("samples beside a failed arm", RunPair, _pair(0, _BASE, baseline=_sampled(_arm("base-1", 1, 0.1), ["a"]), substituted={"run_id": "sub-1", "unit": 1, "setting": {"lr": 0.01}, "error": "nan"})),
    ("a boolean substituted for an integer", RunPair, _run_pair(baseline=1, substituted=True)),
    ("a string substituted for a number", RunPair, _run_pair(baseline=1, substituted="1")),
    ("a null batch with a control", NullBatch, _null_batch()),
]  # fmt: skip


@pytest.mark.parametrize(
    ("case_model", "value"),
    [(model, value) for _, model, value in _ACCEPTED],
    ids=[name for name, _, _ in _ACCEPTED],
)
def test_an_unambiguous_case_is_read_unchanged(case_model: type[BaseModel], value: Payload) -> None:
    loaded = _load(case_model, value)

    assert loaded.cases[0].value == case_model.model_validate_json(json.dumps(value))


@pytest.mark.parametrize("count", [2, 5])
def test_equal_valued_runs_of_different_identity_stay_distinct(count: int) -> None:
    runs = [_run(f"seed-{index}", repetition=index) for index in range(count)]
    loaded = _load(RunBatch, _run_batch(reference=runs, treatment=[_run("t")]))

    reference = loaded.cases[0].value.reference
    assert [run.value for run in reference] == [0.9] * count
    assert [run.run_id for run in reference] == [f"seed-{index}" for index in range(count)]


@pytest.mark.parametrize("setting", [{"flag": True}, {"flag": 1}, {"flag": "1"}, {"flag": 1.5}])
def test_a_setting_keeps_the_json_type_it_was_written_with(setting: Payload) -> None:
    loaded = _load(RunBatch, _run_batch(treatment=[_run("t", setting=setting)]))

    (treatment,) = loaded.cases[0].value.treatment
    assert treatment.setting == setting
    assert type(treatment.setting["flag"]) is type(setting["flag"])
