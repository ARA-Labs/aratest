"""Read an experiment report file, and turn it into a typed case batch.

A report is strict UTF-8 JSON: a repeated object key, a NaN or infinity
constant, and a number too large to be finite are all refused before the
envelope is validated. Each way a file can be unusable raises its own error;
a valid report whose generation stopped raises `GenerationStopped`, never an
empty batch.
"""

from __future__ import annotations

import json
import math
import stat
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel, ValidationError

from aratest.claims import (
    CaseBatch,
    CaseSchemaMismatch,
    Coverage,
    SavedCaseBatch,
)
from aratest.experiments._schemas import (
    ExperimentReport,
    FileRef,
    GenerationReason,
    ReportFormatVersion,
)


class ResultFileError(Exception):
    """A report file cannot be used: it is missing, malformed, or of another schema.

    `path` names the file and `detail` says what is wrong.
    """

    def __init__(self, path: Path, detail: str) -> None:
        super().__init__(f"{path}: {detail}")
        self.path = path
        self.detail = detail


class ReportMissing(ResultFileError):
    """The report path does not exist or is not a regular file."""


class ReportMalformed(ResultFileError):
    """The file is not strict UTF-8 JSON, or its envelope is not a valid `ExperimentReport`.

    A report that breaks the status table is malformed. A validation error
    is chained as the cause.
    """


class ReportSchemaMismatch(ResultFileError):
    """The report is of another format version, or its cases are not the expected case model.

    `case_id` names the offending case when one case's payload fails the
    case model, and is `None` otherwise.
    """

    def __init__(self, path: Path, detail: str, case_id: str | None = None) -> None:
        super().__init__(path, detail)
        self.case_id = case_id


class GenerationOutcome(BaseModel, frozen=True, extra="forbid"):
    """A generation that stopped without a usable batch: why, and what it kept.

    `partial` holds the cases a failed generation kept for inspection; a
    declined generation keeps none.
    """

    status: Literal["failed", "declined"]
    reason: GenerationReason
    partial: SavedCaseBatch | None = None
    supporting_files: tuple[FileRef, ...] = ()


class GenerationStopped(Exception):
    """A valid report says generation failed or was declined; `outcome` holds the details.

    It is not a `ResultFileError`: the file is valid, and its reason is the
    result.
    """

    def __init__(self, path: Path, outcome: GenerationOutcome) -> None:
        super().__init__(
            f"{path}: generation {outcome.status} ({outcome.reason.code}): {outcome.reason.detail}"
        )
        self.path = path
        self.outcome = outcome


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"the key {key!r} appears twice in one object")
        obj[key] = value
    return obj


def _no_constant(constant: str) -> object:
    raise ValueError(f"{constant} is not a JSON number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is not a finite number")
    return value


def _read_text(path: Path) -> str:
    """The file's text; a missing path or a non-file is `ReportMissing`.

    Other I/O failures, such as a permission error, propagate unchanged.
    """

    try:
        status = path.stat()
    except (FileNotFoundError, NotADirectoryError) as error:
        raise ReportMissing(path, "there is no report file") from error
    if not stat.S_ISREG(status.st_mode):
        raise ReportMissing(path, "the report path is not a regular file")
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ReportMalformed(path, f"the file is not UTF-8 text: {error}") from error


def read_report(path: Path) -> ExperimentReport:
    """The experiment report saved at `path`, validated as an envelope.

    The case payloads are left as JSON data: `load_cases` types them.
    Raise `ReportMissing` when there is no regular file at `path`,
    `ReportSchemaMismatch` for a format version this package does not read
    (checked before the rest), and `ReportMalformed` for text that is not
    strict UTF-8 JSON or an envelope that is not a valid report.
    """

    text = _read_text(path)
    try:
        root = json.loads(
            text,
            object_pairs_hook=_unique_keys,
            parse_constant=_no_constant,
            parse_float=_finite_float,
        )
    except ValueError as error:
        raise ReportMalformed(path, f"the file is not strict JSON: {error}") from error
    if not isinstance(root, dict):
        raise ReportMalformed(path, f"the JSON root is {type(root).__name__}, not an object")
    if "format_version" not in root:
        raise ReportMalformed(path, "the report has no format_version")
    version = root["format_version"]
    supported = get_args(ReportFormatVersion)
    if version not in supported or type(version) is not str:
        readable = ", ".join(repr(item) for item in supported)
        raise ReportSchemaMismatch(
            path, f"report format version {version!r} is not supported (reads {readable})"
        )
    try:
        return ExperimentReport.model_validate_json(text)
    except ValidationError as error:
        raise ReportMalformed(path, f"not a valid experiment report: {error}") from error


def _typed[C: BaseModel](path: Path, batch: SavedCaseBatch, case_model: type[C]) -> CaseBatch[C]:
    """`batch` as `case_model` values; a schema or payload mismatch is `ReportSchemaMismatch`."""

    try:
        return batch.typed(case_model)
    except CaseSchemaMismatch as error:
        raise ReportSchemaMismatch(path, str(error)) from error
    except ValidationError as error:
        for saved in batch.cases:
            try:
                case_model.model_validate_json(json.dumps(saved.value, allow_nan=False))
            except ValidationError as case_error:
                raise ReportSchemaMismatch(
                    path,
                    f"case {saved.case_id!r} is not a {case_model.__qualname__}: {case_error}",
                    case_id=saved.case_id,
                ) from case_error
        raise ReportSchemaMismatch(path, str(error)) from error


def load_cases[C: BaseModel](path: Path, case_model: type[C]) -> CaseBatch[C]:
    """The cases of the experiment report at `path`, typed as `case_model`.

    A `complete` report becomes its batch. An `incomplete` report becomes
    its partial batch, whose coverage reasons include the report's reason
    code; `check` withholds a verdict on it. A `failed` or `declined` report
    raises `GenerationStopped` carrying its reason and any partial cases.

    Raise what `read_report` raises for an unusable file, and
    `ReportSchemaMismatch`, chained to the cause, when the batch names
    another schema than `case_model`'s or a case does not validate as
    `case_model`. Raise `CaseSchemaError` when `case_model` declares no
    `case_schema`.
    """

    report = read_report(path)
    if report.status == "failed" or report.status == "declined":
        assert report.reason is not None  # the status table requires one
        raise GenerationStopped(
            path,
            GenerationOutcome(
                status=report.status,
                reason=report.reason,
                partial=report.batch,
                supporting_files=report.supporting_files,
            ),
        )
    assert report.batch is not None  # the status table requires one
    batch = _typed(path, report.batch, case_model)
    if report.status == "complete":
        return batch
    assert report.reason is not None  # the status table requires one
    coverage = batch.coverage
    if report.reason.code in coverage.reasons:
        return batch
    return type(batch)(
        schema_ref=batch.schema_ref,
        cases=batch.cases,
        coverage=Coverage(
            expected=coverage.expected,
            obtained=coverage.obtained,
            rejected=coverage.rejected,
            complete=coverage.complete,
            reasons=(*coverage.reasons, report.reason.code),
        ),
    )
