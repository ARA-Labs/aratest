"""How an ended run is classified, and which of its cases may be checked.

`run_status` settles a run from what its worker left: an adopted report,
the cancellation the service asked for, and whether the worker finished.
`run_batches` reads an adopted report's cases: every complete or incomplete
report gives a per-run batch (an incomplete one has incomplete coverage, so
`check` withholds a verdict on it), and only a complete report also gives
the batch that enters the cumulative checks. A failed, declined, missing, or
unusable report gives no batch at all, so it can never become a pass or a
finding.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from aratest.claims import CaseBatch
from aratest.experiments import (
    GenerationStatus,
    GenerationStopped,
    ResultFileError,
    load_cases,
)
from dissclaimer.continuous._models import CancelCause, RunStatus


def run_status(
    *,
    report_status: GenerationStatus | None,
    cancel_cause: CancelCause | None,
    worker_finished: bool,
    recovering: bool,
) -> RunStatus:
    """The status a run ends with, in this order.

    1. An adopted `complete` report is `complete`, even if a cancel raced it.
    2. A requested cancel is `cancelled` (stop or signal), `timeout`, or
       `interrupted` (the parent died).
    3. Another adopted report gives its own status.
    4. Otherwise the agent failed to deliver: `adapter_error`, except that a
       run found during recovery whose worker never finished is
       `interrupted`.
    """

    if report_status == "complete":
        return "complete"
    match cancel_cause:
        case "stop_now" | "signal":
            return "cancelled"
        case "timeout":
            return "timeout"
        case "parent_died":
            return "interrupted"
        case None:
            pass
    if report_status is not None:
        return report_status
    if recovering and not worker_finished:
        return "interrupted"
    return "adapter_error"


def run_batches[C: BaseModel](
    report: Path, report_status: GenerationStatus | None, case_model: type[C]
) -> tuple[CaseBatch[C] | None, CaseBatch[C] | None]:
    """`(per-run batch, cumulative batch)` of an adopted report at `report`.

    `report_status` is the adopted report's status, or `None` when no report
    was adopted. Only a `complete` report gives a cumulative batch.
    """

    if report_status not in ("complete", "incomplete"):
        return None, None
    try:
        batch = load_cases(report, case_model)
    except (GenerationStopped, ResultFileError):
        return None, None
    return batch, batch if batch.coverage.complete and report_status == "complete" else None
