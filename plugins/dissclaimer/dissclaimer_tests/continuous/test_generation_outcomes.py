"""Generation outcomes: only a complete report enters the cumulative batch.

Reports are real files published with `write_report_atomically`; their
cases are read with the production `run_batches`.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final, get_args

import pytest
from dissclaimer.continuous._models import CancelCause
from dissclaimer.continuous._runs import run_batches, run_status
from hypothesis import given
from hypothesis import strategies as st

from aratest.catalog.cases import Run, RunBatch
from aratest.claims import Case, CaseBatch, Coverage, schema_ref_of
from aratest.experiments import (
    ExperimentReport,
    GenerationReason,
    GenerationStatus,
    write_report_atomically,
)


def _batch(values: list[float], *, missing: int) -> CaseBatch[RunBatch]:
    cases = tuple(
        Case[RunBatch](
            case_id=f"case-{index}",
            value=RunBatch(
                metric="acc",
                reference=(Run(run_id="ref", value=value),),
                treatment=(Run(run_id="t", value=value, setting={"seed": index}),),
            ),
        )
        for index, value in enumerate(values)
    )
    coverage = Coverage(
        expected=len(cases) + missing,
        obtained=len(cases),
        complete=missing == 0,
        reasons=("budget_exhausted",) if missing else (),
    )
    return CaseBatch[RunBatch](schema_ref=schema_ref_of(RunBatch), cases=cases, coverage=coverage)


_VALUES: Final = [0.25, 0.125]

_REPORTS: Final[dict[GenerationStatus, ExperimentReport]] = {
    "complete": ExperimentReport(
        format_version="1", status="complete", batch=_batch(_VALUES, missing=0).saved()
    ),
    "incomplete": ExperimentReport(
        format_version="1",
        status="incomplete",
        reason=GenerationReason(code="budget_exhausted", detail="the budget ran out"),
        batch=_batch(_VALUES, missing=2).saved(),
    ),
    "failed": ExperimentReport(
        format_version="1",
        status="failed",
        reason=GenerationReason(code="gave_up", detail="the runner crashed"),
        batch=_batch(_VALUES, missing=1).saved(),
    ),
    "declined": ExperimentReport(
        format_version="1",
        status="declined",
        reason=GenerationReason(code="exceeds_compute", detail="needs eight GPUs"),
    ),
}


@pytest.mark.parametrize("status", list(_REPORTS))
def test_only_a_complete_report_enters_the_cumulative_batch(
    status: GenerationStatus,
) -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "report.json"
        write_report_atomically(_REPORTS[status], path)
        per_run, cumulative = run_batches(path, status, RunBatch)

    if status == "complete":
        assert per_run is not None and cumulative == per_run
        return
    assert cumulative is None
    if status == "incomplete":
        assert per_run is not None
        assert per_run.coverage.complete is False
    else:
        assert per_run is None


@pytest.mark.parametrize("status", [None, "complete", "incomplete"])
def test_a_missing_or_unadopted_report_gives_no_batch(status: GenerationStatus | None) -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "report.json"
        if status is not None:
            path.write_text('{"format_version": "1", "status": "complete"}', encoding="utf-8")
        assert run_batches(path, status, RunBatch) == (None, None)


_CAUSES: Final[tuple[CancelCause | None, ...]] = (None, *get_args(CancelCause))
_STATUSES: Final[tuple[GenerationStatus | None, ...]] = (None, *get_args(GenerationStatus))


@given(
    report=st.sampled_from(_STATUSES),
    cause=st.sampled_from(_CAUSES),
    finished=st.booleans(),
    recovering=st.booleans(),
)
def test_a_run_is_complete_exactly_when_its_adopted_report_is(
    report: GenerationStatus | None,
    cause: CancelCause | None,
    finished: bool,
    recovering: bool,
) -> None:
    status = run_status(
        report_status=report, cancel_cause=cause, worker_finished=finished, recovering=recovering
    )

    assert (status == "complete") == (report == "complete")
    if report != "complete" and cause is not None:
        assert status in ("cancelled", "timeout", "interrupted")
    if report is None and cause is None:
        expected = "interrupted" if recovering and not finished else "adapter_error"
        assert status == expected
