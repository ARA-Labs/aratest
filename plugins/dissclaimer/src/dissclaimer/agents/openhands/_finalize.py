"""Turn the model's draft report and how the run stopped into the terminal report.

The model writes a draft inside the container; this module decides, on the
host, what is published. It is pure: the draft arrives as bytes, the stop and
the support files as values, and the result is an `ExperimentReport`. The
draft is checked as strict JSON, against the caller-supplied report schema,
and as an `ExperimentReport`; a stopped run never keeps a `complete` status;
untrusted accounting never yields a usable report; and supporting-file
references are rebuilt from files the host extracted and hashed itself.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Final, Literal, assert_never

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ValidationError
from referencing import Registry

from aratest.claims import Coverage, SavedCaseBatch
from aratest.experiments import (
    ExperimentReport,
    FileRef,
    GenerationReason,
    GenerationReasonCode,
    JsonSchema,
)
from dissclaimer.agents.openhands._budget import AccountingState
from dissclaimer.agents.openhands._support import ExtractedFile
from dissclaimer.agents.openhands._task import SUPPORT_NAME

StopKind = Literal[
    "finished",
    "cost_exhausted",
    "iterations_exhausted",
    "wall_timeout",
    "cancelled",
    "accounting_failed",
    "conversation_failed",
    "provider_rejected",
    "workspace_start_failed",
]
"""How the session ended. Only `finished` is a clean finish of the model's own accord."""

_LOCAL_REF_PREFIX: Final[str] = "#/$defs/"
_REDACTED: Final[str] = "[redacted]"


class RequestSchemaInvalid(ValueError):
    """The request's `output_schema` is not a usable, self-contained JSON Schema.

    It must be a valid Draft 2020-12 schema whose `$ref`s all point into its
    own `$defs`; nothing is retrieved over the network.
    """


class SessionStop(BaseModel, frozen=True, extra="forbid"):
    """How the session ended, whether its billing-mode accounting is trusted, and a detail."""

    kind: StopKind
    accounting: AccountingState
    detail: str


class SupportVerified(BaseModel, frozen=True, extra="forbid"):
    """Support files the host extracted, to be published under `directory_name`.

    `directory_name` is the support directory's name beside the report, so
    a published `FileRef.path` is `<directory_name>/<file path>`.
    """

    directory_name: str
    files: tuple[ExtractedFile, ...]


class SupportRejected(BaseModel, frozen=True, extra="forbid"):
    """The support archive was unsafe, oversized, or unreadable; nothing of it is published."""

    detail: str


def _stop_reason(kind: StopKind) -> GenerationReasonCode | None:
    match kind:
        case "finished":
            return None
        case "cost_exhausted" | "iterations_exhausted" | "wall_timeout":
            return "budget_exhausted"
        case "cancelled" | "accounting_failed" | "conversation_failed" | "provider_rejected":
            return "gave_up"
        case "workspace_start_failed":
            return "environment_unbuildable"
        case _:
            assert_never(kind)


def _walk_refs(node: object) -> list[object]:
    refs: list[object] = []
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key == "$ref":
                refs.append(value)
            refs.extend(_walk_refs(value))
    elif isinstance(node, list):
        for value in node:
            refs.extend(_walk_refs(value))
    return refs


def report_validator(output_schema: JsonSchema) -> Draft202012Validator:
    """A Draft 2020-12 validator for `output_schema` that never retrieves anything.

    Raise `RequestSchemaInvalid` when the schema is invalid or holds a `$ref`
    outside its own `$defs`. Call it before any paid work.
    """

    for ref in _walk_refs(output_schema):
        if not isinstance(ref, str) or not ref.startswith(_LOCAL_REF_PREFIX):
            raise RequestSchemaInvalid(f"the output schema holds a non-local $ref: {ref!r}")
    try:
        Draft202012Validator.check_schema(output_schema)
    except SchemaError as error:
        raise RequestSchemaInvalid(f"the output schema is invalid: {error.message}") from error
    return Draft202012Validator(output_schema, registry=Registry())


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


def _read_draft(
    draft: bytes | None, validator: Draft202012Validator, missing: str
) -> ExperimentReport | str:
    """The draft as a report, or why it is unusable."""

    if draft is None:
        return missing
    try:
        document = json.loads(
            draft.decode("utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_no_constant,
            parse_float=_finite_float,
        )
    except (UnicodeDecodeError, ValueError) as error:
        return f"the draft report is not strict UTF-8 JSON ({type(error).__name__})"
    errors = sorted(validator.iter_errors(document), key=lambda error: list(error.path))
    if errors:
        where = "/".join(str(part) for part in errors[0].absolute_path) or "the root"
        return f"the draft report does not match the output schema at {where}"
    try:
        return ExperimentReport.model_validate(document)
    except ValidationError as error:
        return f"the draft report is not a valid experiment report ({error.error_count()} errors)"


def _stopped_batch(batch: SavedCaseBatch, code: GenerationReasonCode) -> SavedCaseBatch:
    """`batch` with the same cases and counts, marked incomplete because of `code`."""

    coverage = batch.coverage
    reasons = coverage.reasons if code in coverage.reasons else (*coverage.reasons, code)
    return SavedCaseBatch(
        schema_ref=batch.schema_ref,
        cases=batch.cases,
        coverage=Coverage(
            expected=coverage.expected,
            obtained=coverage.obtained,
            rejected=coverage.rejected,
            complete=False,
            reasons=reasons,
        ),
    )


def _support_refs(
    draft: ExperimentReport | None, support: SupportVerified
) -> tuple[FileRef, ...] | str:
    """Host-verified references for the draft's support files, or why one is invalid.

    Without a usable draft, every extracted file is referenced. A draft path
    that names no extracted file but does once its leading `support/` (the
    directory's name inside the workspace) is dropped refers to that file: an
    exact match always wins.
    """

    extracted = {item.path: item for item in support.files}
    if draft is None:
        return tuple(
            FileRef(path=f"{support.directory_name}/{item.path}", sha256=item.sha256)
            for item in support.files
        )
    refs: list[FileRef] = []
    for ref in draft.supporting_files:
        item = extracted.get(ref.path)
        if item is None:
            item = extracted.get(ref.path.removeprefix(f"{SUPPORT_NAME}/"))
        if item is None:
            return f"supporting file {ref.path!r} is not a regular file in the support tree"
        refs.append(
            FileRef(
                path=f"{support.directory_name}/{item.path}",
                description=ref.description,
                sha256=item.sha256,
            )
        )
    return tuple(refs)


def _failed(
    code: GenerationReasonCode,
    detail: str,
    batch: SavedCaseBatch | None,
    supporting_files: tuple[FileRef, ...] = (),
) -> ExperimentReport:
    kept = None if batch is None else _stopped_batch(batch, code)
    return ExperimentReport(
        format_version="1",
        status="failed",
        reason=GenerationReason(code=code, detail=detail),
        batch=kept,
        supporting_files=supporting_files,
    )


def _with_stop(
    draft: ExperimentReport,
    stop: SessionStop,
    code: GenerationReasonCode,
    refs: tuple[FileRef, ...],
) -> ExperimentReport:
    """The draft of a run that did not finish cleanly, never more than its cases allow."""

    detail = f"{stop.detail} (the draft said {draft.status})"
    batch = draft.batch
    if draft.status in ("complete", "incomplete") and batch is not None and batch.cases:
        return ExperimentReport(
            format_version="1",
            status="incomplete",
            reason=GenerationReason(code=code, detail=detail),
            batch=_stopped_batch(batch, code),
            supporting_files=refs,
        )
    return _failed(code, detail, batch if draft.status == "failed" else None, refs)


def _scrub(report: ExperimentReport, forbidden: tuple[str, ...]) -> ExperimentReport:
    """`report`, or a `failed` report without its content when it holds a credential."""

    text = report.model_dump_json()
    if not any(secret and secret in text for secret in forbidden):
        return report
    return _failed("gave_up", f"the draft report contained a credential; {_REDACTED}", None)


def finalize(
    draft: bytes | None,
    stop: SessionStop,
    validator: Draft202012Validator,
    support: SupportVerified | SupportRejected,
    *,
    missing_draft: str = "the model wrote no draft report",
    forbidden: tuple[str, ...] = (),
) -> ExperimentReport:
    """The terminal report for a run that ended as `stop` and left `draft` and `support`.

    `validator` checks the draft against the request's output schema (see
    `report_validator`). `draft` is `None` when the model wrote none or it
    could not be retrieved, and `missing_draft` then says why. The rules, in
    order:

    - a workspace that never started is `failed`, `environment_unbuildable`;
    - a draft that is missing, not strict JSON, not schema-valid, or not a
      valid report has no usable cases: `failed`, with the stop's reason, or
      `gave_up` after a clean finish;
    - unresolved accounting is `failed`, `gave_up`, keeping valid cases for
      inspection only, marked incomplete;
    - rejected support, or a draft reference to a file the support tree does
      not hold, is `failed`, `gave_up`, with no supporting files;
    - after a clean finish the draft keeps its status, cases, and reason;
    - after any other stop, a draft with cases becomes `incomplete` with the
      stop's reason and incomplete coverage, keeping case IDs, values, and
      counts; a `failed` draft stays `failed`; a declined or caseless draft
      becomes `failed`.

    Supporting files are always files the host extracted, with the host's
    digests: the draft's references, or every extracted file when the draft
    is unusable. A report whose text holds any `forbidden` string is
    replaced by a `failed` report that repeats none of it.
    """

    code = _stop_reason(stop.kind)
    if stop.kind == "workspace_start_failed":
        return _scrub(_failed("environment_unbuildable", stop.detail, None), forbidden)
    parsed = _read_draft(draft, validator, missing_draft)
    usable = parsed if isinstance(parsed, ExperimentReport) else None
    if isinstance(support, SupportRejected):
        refs: tuple[FileRef, ...] | str = f"the support files were rejected: {support.detail}"
    else:
        refs = _support_refs(usable, support)
    inspectable = () if isinstance(refs, str) else refs
    if usable is None:
        assert isinstance(parsed, str)
        detail = parsed if code is None else f"{stop.detail}; {parsed}"
        return _scrub(_failed(code or "gave_up", detail, None, inspectable), forbidden)
    if stop.accounting == "unresolved":
        detail = f"accounting is unresolved: {stop.detail}"
        return _scrub(_failed("gave_up", detail, usable.batch, inspectable), forbidden)
    if isinstance(refs, str):
        return _scrub(_failed("gave_up", refs, usable.batch), forbidden)
    if code is None:
        kept = ExperimentReport(
            format_version=usable.format_version,
            status=usable.status,
            reason=usable.reason,
            batch=usable.batch,
            supporting_files=refs,
        )
        return _scrub(kept, forbidden)
    return _scrub(_with_stop(usable, stop, code, refs), forbidden)
