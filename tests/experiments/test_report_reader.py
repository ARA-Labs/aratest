"""Reading experiment report files into typed case batches.

Every test writes a real report file and reads it back through
`load_cases` or `read_report`. Case values are drawn inline for the three
catalog case models.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from aratest.catalog.cases import ControlRuns, NullBatch, Run, RunBatch, RunPair, UnitPair
from aratest.claims import CaseBatch, Coverage, NoVerdict
from aratest.experiments import (
    ExperimentReport,
    GenerationReason,
    GenerationStopped,
    ReportMalformed,
    ReportMissing,
    ReportSchemaMismatch,
    load_cases,
    read_report,
)
from aratest.generators import case_batches

# A few repeated values, so equal-valued runs of different identity are common.
_VALUES = st.sampled_from([0.0, 0.5, 0.91, -3.25, 1e300])
_ERRORS = st.sampled_from(["CUDA out of memory", "timeout after 3600 s"])
_DIGEST = "ab" * 32


@st.composite
def _runs(draw: st.DrawFn, prefix: str, size: int, setting: dict[str, Any]) -> tuple[Run, ...]:
    """`size` runs, one per repetition, each succeeding with samples or failing."""

    runs: list[Run] = []
    for repetition in range(size):
        run_id = f"{prefix}-{repetition}"
        if draw(st.booleans()):
            runs.append(
                Run(
                    run_id=run_id,
                    repetition=repetition,
                    setting=setting,
                    error=draw(_ERRORS),
                )
            )
            continue
        samples = draw(st.lists(_VALUES, max_size=3))
        runs.append(
            Run(
                run_id=run_id,
                repetition=repetition,
                setting=setting,
                value=draw(_VALUES),
                samples=tuple(samples),
                sample_ids=tuple(f"row-{index}" for index in range(len(samples))),
                evidence_digest=draw(st.none() | st.just(_DIGEST)),
            )
        )
    return tuple(runs)


@st.composite
def _controls(draw: st.DrawFn, min_size: int) -> tuple[ControlRuns, ...]:
    count = draw(st.integers(min_value=min_size, max_value=2))
    return tuple(
        ControlRuns(
            control_id=f"control-{index}",
            runs=draw(_runs(f"control-{index}", draw(st.integers(1, 2)), {"label": "shuffled"})),
        )
        for index in range(count)
    )


@st.composite
def _run_batches(draw: st.DrawFn) -> RunBatch:
    size = draw(st.integers(min_value=1, max_value=3))
    return RunBatch(
        metric="accuracy",
        reference=draw(_runs("reference", size, {"seed": 42})),
        treatment=draw(_runs("treatment", size, {"seed": 43, "deterministic": True})),
        controls=draw(_controls(0)),
    )


@st.composite
def _run_pairs(draw: st.DrawFn) -> RunPair:
    pairs: list[UnitPair] = []
    for unit in range(draw(st.integers(min_value=1, max_value=3))):
        ids = tuple(f"key-{index}" for index in range(draw(st.integers(0, 2))))

        def arm(name: str, level: float, unit: int = unit, ids: tuple[str, ...] = ids) -> Run:
            if not ids and draw(st.booleans()):
                return Run(run_id=f"{name}-{unit}", unit=unit, setting={"lr": level}, error="nan")
            return Run(
                run_id=f"{name}-{unit}",
                unit=unit,
                setting={"lr": level},
                value=draw(_VALUES),
                samples=tuple(draw(_VALUES) for _ in ids),
                sample_ids=ids,
            )

        pairs.append(UnitPair(unit=unit, baseline=arm("base", 0.1), substituted=arm("sub", 0.01)))
    return RunPair(
        metric="loss",
        factor="lr",
        baseline_value=0.1,
        substituted_value=0.01,
        pairs=tuple(pairs),
        controls=draw(_controls(0)),
    )


@st.composite
def _null_batches(draw: st.DrawFn) -> NullBatch:
    return NullBatch(
        metric="rejection_rate",
        null_factor="permutation",
        null_level=True,
        null_runs=draw(_runs("null", draw(st.integers(1, 3)), {"permutation": True})),
        controls=draw(_controls(1)),
    )


def _write(directory: str, report: dict[str, Any] | str) -> Path:
    path = Path(directory) / "report.json"
    text = report if isinstance(report, str) else json.dumps(report)
    path.write_text(text, encoding="utf-8")
    return path


def _report[C: BaseModel](batch: CaseBatch[C], /, **fields: Any) -> dict[str, Any]:
    """A valid report envelope as JSON data: complete with `batch`, unless `fields` say otherwise."""

    report: dict[str, Any] = {"format_version": "1", "status": "complete", "batch": batch.saved()}
    report.update(fields)
    data: dict[str, Any] = ExperimentReport.model_validate(report).model_dump(mode="json")
    return data


def _incomplete[C: BaseModel](batch: CaseBatch[C], missing: int) -> CaseBatch[C]:
    coverage = Coverage(
        expected=len(batch.cases) + missing,
        obtained=len(batch.cases),
        complete=False,
        reasons=("2 seeds did not finish",),
    )
    return type(batch)(schema_ref=batch.schema_ref, cases=batch.cases, coverage=coverage)


_MODELS: list[tuple[type[BaseModel], st.SearchStrategy[Any]]] = [
    (RunBatch, _run_batches()),
    (RunPair, _run_pairs()),
    (NullBatch, _null_batches()),
]


@pytest.mark.parametrize(("case_model", "cases"), _MODELS)
@given(data=st.data())
def test_a_complete_report_round_trips_every_run(
    case_model: type[BaseModel], cases: st.SearchStrategy[Any], data: st.DataObject
) -> None:
    batch = data.draw(case_batches(cases, case_model=case_model, max_size=3))

    with TemporaryDirectory() as directory:
        path = _write(directory, _report(batch))
        loaded = load_cases(path, case_model)

    assert loaded == batch


@pytest.mark.parametrize(("case_model", "cases"), _MODELS)
@given(data=st.data())
def test_an_incomplete_report_keeps_its_cases_and_its_incomplete_coverage(
    case_model: type[BaseModel], cases: st.SearchStrategy[Any], data: st.DataObject
) -> None:
    batch = _incomplete(data.draw(case_batches(cases, case_model=case_model, min_size=1)), 2)
    reason = data.draw(st.sampled_from(["budget_exhausted", "gave_up"]))

    with TemporaryDirectory() as directory:
        path = _write(
            directory,
            _report(batch, status="incomplete", reason={"code": reason, "detail": "stopped"}),
        )
        loaded = load_cases(path, case_model)

    assert loaded.cases == batch.cases
    assert not loaded.coverage.complete
    assert loaded.coverage.reasons == (*batch.coverage.reasons, reason)


@pytest.mark.parametrize(
    ("status", "code", "partial"),
    [
        ("failed", "environment_unbuildable", False),
        ("failed", "baseline_not_reproduced", True),
        ("declined", "not_admitted", False),
        ("declined", "exceeds_compute", False),
    ],
)
@given(batch=case_batches(_run_batches(), case_model=RunBatch, min_size=1, max_size=2))
def test_a_stopped_generation_raises_with_its_reason_and_partial_cases(
    status: str, code: str, partial: bool, batch: CaseBatch[RunBatch]
) -> None:
    kept = _incomplete(batch, 1).saved() if partial else None
    files = [{"path": "logs/agent.log", "description": "the agent's log"}]

    with TemporaryDirectory() as directory:
        path = _write(
            directory,
            _report(
                batch,
                status=status,
                reason={"code": code, "detail": "the GPU image does not build"},
                batch=kept,
                supporting_files=files,
            ),
        )
        with pytest.raises(GenerationStopped) as raised:
            load_cases(path, RunBatch)

    outcome = raised.value.outcome
    assert (outcome.status, outcome.reason.code) == (status, code)
    assert outcome.partial == kept
    assert [ref.path for ref in outcome.supporting_files] == ["logs/agent.log"]
    assert outcome.reason.as_no_verdict().stage == "generation"


def test_a_budget_exhausted_reason_is_shown_as_gave_up() -> None:
    reason = GenerationReason(code="budget_exhausted", detail="spent the run budget")

    assert reason.as_no_verdict() == NoVerdict(reason="gave_up", detail="spent the run budget")


_RUN = {"run_id": "r1", "value": 0.9}
_RUN_BATCH = {"metric": "accuracy", "reference": [_RUN], "treatment": [{**_RUN, "run_id": "r2"}]}


def _envelope(**fields: Any) -> dict[str, Any]:
    report: dict[str, Any] = {
        "format_version": "1",
        "status": "complete",
        "reason": None,
        "batch": {
            "schema_ref": {"id": "aratest.run-batch", "version": "1"},
            "cases": [{"case_id": "seed-batch-1", "value": _RUN_BATCH}],
            "coverage": {"expected": 1, "obtained": 1, "complete": True, "reasons": []},
        },
        "supporting_files": [],
    }
    report.update(fields)
    return report


def _with_coverage(complete: bool, cases: int = 1) -> dict[str, Any]:
    batch = _envelope()["batch"]
    batch["cases"] = batch["cases"][:cases]
    batch["coverage"] = {
        "expected": cases + (0 if complete else 1),
        "obtained": cases,
        "complete": complete,
        "reasons": [] if complete else ["a seed timed out"],
    }
    return batch


_STOPPED = {"code": "gave_up", "detail": "no progress"}

_UNUSABLE: list[tuple[str, Callable[[str], Path], type[Exception]]] = [
    ("missing file", lambda d: Path(d) / "absent.json", ReportMissing),
    ("a directory", lambda d: Path(d), ReportMissing),
    ("not UTF-8", lambda d: _write_bytes(d, b"\xff\xfe{}"), ReportMalformed),
    ("not JSON", lambda d: _write(d, "{not json"), ReportMalformed),
    ("a repeated key", lambda d: _write(d, '{"status": "complete", "status": "failed"}'), ReportMalformed),
    ("a NaN", lambda d: _write(d, json.dumps(_envelope()).replace("0.9", "NaN")), ReportMalformed),
    ("an overflowing number", lambda d: _write(d, json.dumps(_envelope()).replace("0.9", "1e999")), ReportMalformed),
    ("a JSON array", lambda d: _write(d, "[]"), ReportMalformed),
    ("no format version", lambda d: _write(d, {k: v for k, v in _envelope().items() if k != "format_version"}), ReportMalformed),
    ("format version 2", lambda d: _write(d, _envelope(format_version="2")), ReportSchemaMismatch),
    ("an integer format version", lambda d: _write(d, _envelope(format_version=1)), ReportSchemaMismatch),
    ("a verdict field", lambda d: _write(d, _envelope(verdict="holds")), ReportMalformed),
    ("complete with a reason", lambda d: _write(d, _envelope(reason=_STOPPED)), ReportMalformed),
    ("complete with partial coverage", lambda d: _write(d, _envelope(batch=_with_coverage(False))), ReportMalformed),
    ("complete without a batch", lambda d: _write(d, _envelope(batch=None)), ReportMalformed),
    ("incomplete without a reason", lambda d: _write(d, _envelope(status="incomplete", batch=_with_coverage(False))), ReportMalformed),
    ("incomplete without cases", lambda d: _write(d, _envelope(status="incomplete", reason=_STOPPED, batch=_with_coverage(False, 0))), ReportMalformed),
    ("incomplete with full coverage", lambda d: _write(d, _envelope(status="incomplete", reason=_STOPPED)), ReportMalformed),
    ("incomplete as not admitted", lambda d: _write(d, _envelope(status="incomplete", reason={**_STOPPED, "code": "not_admitted"}, batch=_with_coverage(False))), ReportMalformed),
    ("failed with full coverage", lambda d: _write(d, _envelope(status="failed", reason=_STOPPED)), ReportMalformed),
    ("declined with cases", lambda d: _write(d, _envelope(status="declined", reason={**_STOPPED, "code": "exceeds_compute"}, batch=_with_coverage(False))), ReportMalformed),
    ("declined for a budget", lambda d: _write(d, _envelope(status="declined", reason={**_STOPPED, "code": "budget_exhausted"}, batch=None)), ReportMalformed),
    ("an escaping supporting file", lambda d: _write(d, _envelope(supporting_files=[{"path": "../secrets.txt"}])), ReportMalformed),
    ("an absolute supporting file", lambda d: _write(d, _envelope(supporting_files=[{"path": "/etc/passwd"}])), ReportMalformed),
    ("another case schema", lambda d: _write(d, _envelope(batch={**_with_coverage(True), "schema_ref": {"id": "aratest.run-pair", "version": "1"}})), ReportSchemaMismatch),
]  # fmt: skip


def _write_bytes(directory: str, raw: bytes) -> Path:
    path = Path(directory) / "report.json"
    path.write_bytes(raw)
    return path


@pytest.mark.parametrize(
    ("make", "error"),
    [(make, error) for _, make, error in _UNUSABLE],
    ids=[name for name, _, _ in _UNUSABLE],
)
def test_each_unusable_report_raises_its_own_adapter_error(
    make: Callable[[str], Path], error: type[Exception]
) -> None:
    with TemporaryDirectory() as directory:
        path = make(directory)
        with pytest.raises(error) as raised:
            load_cases(path, RunBatch)

    assert type(raised.value) is error
    assert raised.value.path == path


def test_a_case_that_is_not_the_case_model_is_named() -> None:
    batch = _with_coverage(True, 1)
    batch["cases"] = [
        {"case_id": "good", "value": _RUN_BATCH},
        {"case_id": "bad", "value": {**_RUN_BATCH, "metric": 7}},
    ]
    batch["coverage"] = {"expected": 2, "obtained": 2, "complete": True, "reasons": []}

    with TemporaryDirectory() as directory:
        path = _write(directory, _envelope(batch=batch))
        envelope = read_report(path)
        with pytest.raises(ReportSchemaMismatch) as raised:
            load_cases(path, RunBatch)

    assert envelope.batch is not None and len(envelope.batch.cases) == 2
    assert raised.value.case_id == "bad"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads files regardless of permissions")
def test_an_unreadable_report_is_not_reported_missing() -> None:
    with TemporaryDirectory() as directory:
        path = _write(directory, _envelope())
        path.chmod(0)
        try:
            with pytest.raises(PermissionError):
                load_cases(path, RunBatch)
        finally:
            path.chmod(0o600)
