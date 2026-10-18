"""`ScriptedAgent`: the smallest `ExperimentAgent`, which publishes a report it was given."""

from __future__ import annotations

from pathlib import Path

from aratest.experiments._agent import write_report_atomically
from aratest.experiments._schemas import ExperimentReport, ExperimentRequest


class ScriptedAgent:
    """An `ExperimentAgent` that publishes one precomputed `ExperimentReport`.

    It is for a caller that already holds the report, for example
    measurements computed by its own code, and wants to feed them through
    the same file contract a real agent uses: `run(request)` publishes the
    report at `request.output_path` with `write_report_atomically` and
    returns that path.

    It ignores the request's task and ARA: it runs no experiment, reads no
    ARA, starts no process, and its report says nothing about whether a
    real agent would produce the same measurements. The report must hold
    cases of the case model the request asks for, or reading it raises
    `ReportSchemaMismatch`.
    """

    def __init__(self, report: ExperimentReport) -> None:
        self.report = report

    def run(self, request: ExperimentRequest) -> Path:
        """Publish the report at `request.output_path` and return that path.

        Raise what `write_report_atomically` raises, for example
        `OutputPathOccupied` when something is already at the path.
        """

        return write_report_atomically(self.report, request.output_path)
