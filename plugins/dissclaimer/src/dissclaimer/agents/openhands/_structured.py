"""General structured tasks using the production OpenHands session and publication policy."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, Field, JsonValue, StrictStr, TypeAdapter, model_validator
from referencing import Registry
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012, Schema, SchemaResource, UnknownDialect

from aratest.experiments import FileRef, OutputPathRejected, require_fresh_output
from aratest.persistence import atomic_publish_exclusive
from dissclaimer.agents.openhands._agent import (
    OperationalFailure,
    RequestRejected,
    _draft,
    _fresh,
    _mountable_input,
    _publish_event_log,
    _publish_support,
    _support,
    _with_status,
)
from dissclaimer.agents.openhands._config import OpenHandsAgentConfig
from dissclaimer.agents.openhands._events import EVENT_LOG_NAME, EventLogRecord, EventLogStatus
from dissclaimer.agents.openhands._finalize import (
    RequestSchemaInvalid,
    SessionStop,
    StopKind,
    SupportRejected,
    _finite_float,
    _no_constant,
    _unique_keys,
)
from dissclaimer.agents.openhands._provider import cache_volumes, require_provider
from dissclaimer.agents.openhands._state import (
    RESERVED_NAMES,
    UsageAccounting,
    UsageRecord,
    publish_usage,
    update_workspace_event_log,
    usage_record,
)
from dissclaimer.agents.openhands._support import ArchiveLimits, ExtractedFile, _safe_raw
from dissclaimer.agents.openhands._task import ARA_MOUNT, DRAFT_PATH, SUPPORT_NAME, SUPPORT_PATH

_JSON_OBJECT: Final = TypeAdapter(dict[str, JsonValue])
_SOURCE_CHUNK_BYTES: Final[int] = 1 << 16
_ABSOLUTE_TIME: Final[TypeAdapter[float]] = TypeAdapter(
    Annotated[float, Field(strict=True, allow_inf_nan=False)]
)
_CREDENTIAL_NAMES: Final[frozenset[str]] = frozenset(
    {
        ".netrc",
        ".npmrc",
        ".pypirc",
        "credentials",
        "credentials.json",
        "credentials.yaml",
        "credentials.yml",
        "credentials.ini",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        "service-account.json",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
    }
)
_CREDENTIAL_DIRECTORIES: Final[frozenset[str]] = frozenset(
    {".ssh", ".aws", ".azure", ".gnupg", "gcloud"}
)
_CREDENTIAL_SUFFIXES: Final[tuple[str, ...]] = (".pem", ".key", ".p12", ".pfx")


def _nodes(value: object) -> Iterator[object]:
    stack: list[object] = [value]
    while stack:
        current = stack.pop()
        yield current
        if isinstance(current, dict):
            stack.extend(current.keys())
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def _schema_validator(schema: dict[str, JsonValue]) -> Draft202012Validator:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        raise RequestSchemaInvalid("the output schema is not valid Draft 2020-12") from error
    for value in _nodes(schema):
        if isinstance(value, float) and not math.isfinite(value):
            raise RequestSchemaInvalid("the output schema contains a nonfinite number")
        if isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as error:
                raise RequestSchemaInvalid(
                    "the output schema contains an invalid string"
                ) from error
    root = DRAFT202012.create_resource(schema)
    registry: Registry[Schema] = Registry()
    resolver = registry.resolver_with_root(root)
    pending: list[SchemaResource] = [root]
    seen: set[int] = set()
    while pending:
        resource = pending.pop()
        node = resource.contents
        identity = id(node)
        if identity in seen:
            continue
        seen.add(identity)
        if isinstance(node, bool):
            continue
        if any(key in node for key in ("$id", "$dynamicRef", "$recursiveRef")):
            raise RequestSchemaInvalid("schema resources and dynamic references are not supported")
        dialect = node.get("$schema")
        if dialect is not None and dialect != "https://json-schema.org/draft/2020-12/schema":
            raise RequestSchemaInvalid("the output schema must use Draft 2020-12")
        if "$ref" in node:
            reference = node["$ref"]
            if not isinstance(reference, str) or not reference.startswith("#/$defs/"):
                raise RequestSchemaInvalid("the output schema holds a non-local reference")
            try:
                target = resolver.lookup(reference).contents
            except Unresolvable as error:
                raise RequestSchemaInvalid(
                    "the output schema contains an unresolved reference"
                ) from error
            if not isinstance(target, (dict, bool)):
                raise RequestSchemaInvalid("the output schema reference does not target a schema")
            try:
                Draft202012Validator.check_schema(target)
            except SchemaError as error:
                raise RequestSchemaInvalid("the reference target is not a valid schema") from error
            pending.append(DRAFT202012.create_resource(target))
        try:
            pending.extend(resource.subresources())
        except UnknownDialect as error:
            raise RequestSchemaInvalid("the output schema must use Draft 2020-12") from error
    return Draft202012Validator(schema, registry=registry)


class StructuredTaskRequest(BaseModel, frozen=True, extra="forbid"):
    """One task with a read-only input directory and an exact JSON object response schema."""

    task: Annotated[StrictStr, Field(min_length=1)]
    input_path: Path
    output_path: Path
    output_schema: dict[str, JsonValue]

    @model_validator(mode="after")
    def _valid(self) -> Self:
        if not self.task.strip():
            raise ValueError("the task must not be blank")
        self.task.encode("utf-8")
        _schema_validator(self.output_schema)
        return self


class StructuredOutput(BaseModel, frozen=True, extra="forbid"):
    """Pure output validation; raw bytes are excluded from JSON serialization."""

    status: Literal["completed", "invalid_output", "stopped"]
    response: dict[str, JsonValue] | None
    reason: str | None
    raw: bytes | None = Field(repr=False, exclude=True)


class StructuredTaskResult(BaseModel, frozen=True, extra="forbid"):
    """Published terminal outcome, including host-verified evidence and accounting."""

    format_version: Literal["structured-task-result-v1"] = "structured-task-result-v1"
    status: Literal["completed", "invalid_output", "stopped"]
    response: dict[str, JsonValue] | None
    reason: str | None
    stop: StopKind
    usage: UsageRecord
    supporting_files: tuple[ExtractedFile, ...] = ()
    raw_draft: ExtractedFile | None = None
    event_log: EventLogRecord | None = None
    event_log_path: str | None = None
    usage_path: Literal["usage.json"] = "usage.json"
    workspace_path: Literal["workspace.json"] = "workspace.json"

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.stop != self.usage.stop:
            raise ValueError("result and usage must name the same stop")
        if self.status == "completed":
            if self.stop != "finished" or self.response is None or self.reason is not None:
                raise ValueError("completed requires a finished session and validated response")
        elif self.response is not None or self.reason is None:
            raise ValueError("noncompleted results carry a reason, not a response")
        if self.status == "stopped" and self.stop == "finished":
            raise ValueError("stopped requires a nonfinished session")
        if self.status == "invalid_output" and self.stop != "finished":
            raise ValueError("invalid_output requires a finished session")
        return self


def _credential_artifact(name: str, *, directory: bool) -> bool:
    folded = name.casefold()
    return (
        folded == ".env"
        or folded.startswith(".env.")
        or folded in _CREDENTIAL_NAMES
        or (directory and folded in _CREDENTIAL_DIRECTORIES)
        or (not directory and folded.endswith(_CREDENTIAL_SUFFIXES))
    )


def _raise_source_error(error: OSError) -> None:
    raise error


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("structured task execution deadline exhausted during input preparation")


def _screen_source_file(path: Path, forbidden: tuple[str, ...], deadline: float | None) -> None:
    overlap = (
        max((len(secret.encode("utf-8")) * 6 for secret in forbidden if secret), default=0) + 12
    )
    tail = b""
    _check_deadline(deadline)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise RequestRejected("structured input files must be regular files")
        while True:
            _check_deadline(deadline)
            chunk = os.read(descriptor, _SOURCE_CHUNK_BYTES)
            if not chunk:
                break
            window = tail + chunk
            if not _safe_raw(window, forbidden):
                raise RequestRejected("the input contains the configured execution credential")
            tail = window[-overlap:]
    finally:
        os.close(descriptor)


def _validate_structured_input(
    request: StructuredTaskRequest,
    input_path: Path,
    forbidden: tuple[str, ...],
    *,
    execution_deadline: float | None = None,
) -> None:
    schema_bytes = _JSON_OBJECT.dump_json(request.output_schema)
    if not _safe_raw(request.task.encode("utf-8"), forbidden) or not _safe_raw(
        schema_bytes, forbidden
    ):
        raise RequestRejected("the task or schema contains the configured execution credential")
    try:
        if _credential_artifact(input_path.name, directory=True):
            raise RequestRejected("the input contains a refused credential artifact")
        if not _safe_raw(str(input_path).encode("utf-8"), forbidden):
            raise RequestRejected("the input path contains the configured execution credential")
        for directory, directories, files in os.walk(input_path, onerror=_raise_source_error):
            _check_deadline(execution_deadline)
            root = Path(directory)
            for name in (*directories, *files):
                path = root / name
                status = path.lstat()
                is_directory = stat.S_ISDIR(status.st_mode)
                if not is_directory and not stat.S_ISREG(status.st_mode):
                    raise RequestRejected("the input contains a link or special file")
                if _credential_artifact(name, directory=is_directory):
                    raise RequestRejected("the input contains a refused credential artifact")
                if not _safe_raw(
                    path.relative_to(input_path).as_posix().encode("utf-8"), forbidden
                ):
                    raise RequestRejected(
                        "the input path contains the configured execution credential"
                    )
                if not is_directory:
                    _screen_source_file(path, forbidden, execution_deadline)
    except TimeoutError:
        raise
    except (OSError, UnicodeError) as error:
        raise RequestRejected("the input could not be screened safely") from error


def _snapshot_input(source: Path, destination: Path, deadline: float) -> None:
    """Freeze readable container input beneath a host-private staging parent."""
    destination.mkdir(mode=0o755)
    destination.chmod(0o755)
    pending: list[tuple[int, Path]] = [
        (os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW), destination)
    ]
    try:
        while pending:
            descriptor, target = pending.pop()
            try:
                _check_deadline(deadline)
                before = os.fstat(descriptor)
                with os.scandir(descriptor) as entries:
                    for entry in entries:
                        _check_deadline(deadline)
                        child = os.open(
                            entry.name,
                            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                            dir_fd=descriptor,
                        )
                        try:
                            status = os.fstat(child)
                            path = target / entry.name
                            if stat.S_ISDIR(status.st_mode):
                                path.mkdir(mode=0o755)
                                path.chmod(0o755)
                                pending.append((child, path))
                                child = -1
                            elif stat.S_ISREG(status.st_mode):
                                mode = 0o755 if status.st_mode & 0o111 else 0o644
                                output = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
                                with os.fdopen(output, "wb") as writer:
                                    os.fchmod(writer.fileno(), mode)
                                    while payload := os.read(child, _SOURCE_CHUNK_BYTES):
                                        _check_deadline(deadline)
                                        writer.write(payload)
                                after = os.fstat(child)
                                if (
                                    status.st_dev,
                                    status.st_ino,
                                    status.st_size,
                                    status.st_mtime_ns,
                                    status.st_ctime_ns,
                                ) != (
                                    after.st_dev,
                                    after.st_ino,
                                    after.st_size,
                                    after.st_mtime_ns,
                                    after.st_ctime_ns,
                                ):
                                    raise RequestRejected(
                                        "an input file changed while freezing its snapshot"
                                    )
                            else:
                                raise RequestRejected("the input contains a link or special file")
                        finally:
                            if child >= 0:
                                os.close(child)
                after = os.fstat(descriptor)
                if (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_dev,
                    after.st_ino,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                ):
                    raise RequestRejected("an input directory changed while freezing its snapshot")
            finally:
                os.close(descriptor)
    except TimeoutError:
        raise
    except OSError as error:
        raise RequestRejected("the input snapshot could not be frozen safely") from error
    finally:
        for descriptor, _ in pending:
            os.close(descriptor)


def validate_structured_input(
    request: StructuredTaskRequest,
    *,
    forbidden: tuple[str, ...],
) -> None:
    """Reject known execution credentials, documented credential artifacts and unsafe input files.

    This preflight does not discover arbitrary secrets or isolate the execution
    key from model-written code. Source traversal and read failures fail closed.
    """

    input_path = _mountable_input(
        request.input_path, request.output_path.parent.resolve(strict=True)
    )
    _validate_structured_input(request, input_path, forbidden)


def _safe_support_file(staging: Path, item: ExtractedFile, forbidden: tuple[str, ...]) -> bool:
    try:
        path = item.path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return _safe_raw(path, forbidden) and _safe_raw(
        (staging / SUPPORT_NAME / item.path).read_bytes(), forbidden
    )


def validate_structured_output(
    draft: bytes | None,
    stop: SessionStop,
    output_schema: dict[str, JsonValue],
    *,
    forbidden: tuple[str, ...] = (),
    missing_draft: str = "the model wrote no structured response",
) -> StructuredOutput:
    """Validate strict UTF-8 JSON and retain only credential-screened raw evidence."""

    validator = _schema_validator(output_schema)
    raw = draft if draft is not None and _safe_raw(draft, forbidden) else None
    if stop.kind != "finished":
        return StructuredOutput(
            status="stopped", response=None, raw=raw, reason=f"the session stopped: {stop.kind}"
        )
    if stop.accounting == "unresolved":
        return StructuredOutput(
            status="invalid_output", response=None, raw=raw, reason="final accounting is unresolved"
        )
    reason: str | None = None
    response: dict[str, JsonValue] | None = None
    if draft is None:
        reason = (
            missing_draft
            if _safe_raw(missing_draft.encode("utf-8"), forbidden)
            else "draft unavailable"
        )
    elif raw is None:
        reason = "the structured response contained a credential; withheld"
    else:
        try:
            document: object = json.loads(
                draft.decode("utf-8"),
                object_pairs_hook=_unique_keys,
                parse_constant=_no_constant,
                parse_float=_finite_float,
            )
            for node in _nodes(document):
                if isinstance(node, str):
                    node.encode("utf-8")
                    if any(secret and secret in node for secret in forbidden):
                        return StructuredOutput(
                            status="invalid_output",
                            response=None,
                            raw=None,
                            reason="the structured response contained a credential; withheld",
                        )
            response = _JSON_OBJECT.validate_python(document, strict=True)
            if next(validator.iter_errors(response), None) is not None:
                reason = "the structured response does not match the output schema"
                response = None
        except (ValueError, UnicodeError, RecursionError, OverflowError):
            reason = "the structured response is not a strict UTF-8 JSON object"
    return StructuredOutput(
        status="completed" if response is not None else "invalid_output",
        response=response,
        reason=reason,
        raw=raw,
    )


def _prepare(request: StructuredTaskRequest) -> tuple[Path, Path, Path, Path]:
    output = require_fresh_output(request.output_path)
    if output.parent.resolve(strict=True) != output.parent:
        raise RequestRejected("the run directory must be fully resolved")
    if output.name in RESERVED_NAMES:
        raise RequestRejected("the output name is reserved for host state")
    support = output.with_name(f"{output.name}.support")
    raw = output.with_name(f"{output.name}.draft")
    for path in (support, raw, *(output.parent / name for name in sorted(RESERVED_NAMES))):
        _fresh(path)
    return output, support, raw, _mountable_input(request.input_path, output.parent)


def _message(request: StructuredTaskRequest, *, enable_terminal: bool) -> str:
    schema = _JSON_OBJECT.dump_json(request.output_schema, indent=2).decode("utf-8")
    capabilities = (
        "Work under /workspace; you may write and execute your own code."
        if enable_terminal
        else "Use only the available file editor to read input and create JSON/data files; no code execution or network fetching."
    )
    return f"""Execute the following structured task autonomously.

Rules:
- Input files are mounted read-only at {ARA_MOUNT}. Do not modify them.
- {capabilities}
- Write exactly one UTF-8 JSON object to {DRAFT_PATH}, matching the schema below.
  The host publishes it; ignore other output locations named in the task.
- Put optional supporting data and evidence under {SUPPORT_PATH}/. The host archives
  all safe regular files there; do not add supporting-file fields unless the schema asks.
- Links, special files, oversized output and credentials are refused.
- {SUPPORT_PATH}/{EVENT_LOG_NAME} is reserved for the host; do not create it.
- If you cannot finish, stop. Never fabricate a successful response.

Task:
{request.task}

Response JSON schema:
{schema}
"""


def _publish(
    result: StructuredTaskResult,
    raw: bytes | None,
    staging: Path,
    support: Path,
    raw_path: Path,
    output: Path,
) -> tuple[StructuredTaskResult, tuple[BaseException, ...], bool]:
    errors: list[BaseException] = []
    try:
        publish_usage(output.parent, result.usage)
    except OSError as error:
        errors.append(error)
    event_log = result.event_log
    staged_log = event_log is not None and event_log.status == "staged"
    ready = False
    evidence_published = True
    if result.supporting_files or staged_log:
        try:
            os.mkdir(support, 0o700)
            ready = True
        except OSError as error:
            errors.append(error)
            evidence_published = not result.supporting_files
    if result.supporting_files and ready:
        try:
            _publish_support(
                tuple(
                    FileRef(path=item.path, sha256=item.sha256) for item in result.supporting_files
                ),
                staging / SUPPORT_NAME,
                support,
            )
        except OSError as error:
            errors.append(error)
            evidence_published = False
    if event_log is not None and staged_log:
        status: EventLogStatus = "publish_failed"
        if ready:
            try:
                _publish_event_log(staging / EVENT_LOG_NAME, support)
                status = "published"
            except OSError as error:
                errors.append(error)
        event_log = _with_status(event_log, status)
        try:
            update_workspace_event_log(output.parent, event_log)
        except (OSError, ValueError) as error:
            errors.append(error)
        result = StructuredTaskResult.model_validate(
            {
                **result.model_dump(),
                "event_log": event_log,
                "event_log_path": f"{support.name}/{EVENT_LOG_NAME}"
                if status == "published"
                else None,
            }
        )
    if raw is not None:
        try:
            atomic_publish_exclusive(raw_path, raw)
        except OSError as error:
            errors.append(error)
            evidence_published = False
    if not evidence_published:
        return result, tuple(errors), False
    try:
        require_fresh_output(output)
        atomic_publish_exclusive(output, result.model_dump_json(indent=2).encode("utf-8") + b"\n")
    except (OSError, ValueError, OutputPathRejected) as error:
        errors.append(error)
        return result, tuple(errors), False
    return result, tuple(errors), True


def _settle_structured_run(
    staging: Path,
    *,
    report_path: Path | None,
    usage: UsageRecord | None,
    cleanup: str,
    host_errors: tuple[BaseException, ...],
    failure: BaseException | None,
) -> None:
    errors = list(host_errors)
    cleanup_failed = False
    try:
        shutil.rmtree(staging)
    except OSError as error:
        errors.append(error)
        cleanup_failed = True
    accounting: UsageAccounting = "unknown" if usage is None else usage.accounting
    if isinstance(failure, OperationalFailure):
        if not cleanup_failed and not host_errors:
            raise failure
        errors.extend(failure.host_errors)
        report_path = failure.report_path if failure.report_path is not None else report_path
        accounting = failure.accounting
        cleanup = failure.cleanup
    elif failure is not None:
        if not cleanup_failed and not host_errors and cleanup != "unresolved":
            raise failure
        errors.append(failure)
    if errors or accounting == "unknown" or cleanup == "unresolved":
        raise OperationalFailure(
            report_path=report_path,
            accounting=accounting,
            cleanup=cleanup,
            host_errors=tuple(errors),
        ) from failure


def run_structured_task(
    request: StructuredTaskRequest,
    config: OpenHandsAgentConfig,
    *,
    execution_deadline: float | None = None,
) -> StructuredTaskResult:
    """Run in a fresh Docker context; publish a terminal result or raise OperationalFailure.

    No provider SDK is imported until execution. Unknown accounting, unconfirmed
    container removal and any persistence error leave the run unsettled even
    when its terminal result was published. They must not release its budget.
    """

    started_at = time.monotonic()
    deadline = started_at + config.budget.max_wall_seconds
    if execution_deadline is not None:
        deadline = min(deadline, _ABSOLUTE_TIME.validate_python(execution_deadline))
    output, support_path, raw_path, input_path = _prepare(request)
    _schema_validator(request.output_schema)
    secret = require_provider(
        config.llm.env_prefix, os.environ, credential_safety=config.credential_safety
    )
    cache_volumes(config.runtime.cache_mounts, protected=(input_path, output.parent))
    forbidden: tuple[str, ...] = (secret,)
    os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
    from dissclaimer.agents.openhands._session import OpenHandsSession

    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.staging-", dir=output.parent))
    session: OpenHandsSession | None = None
    usage: UsageRecord | None = None
    errors: tuple[BaseException, ...] = ()
    published = False
    failure: BaseException | None = None
    try:
        try:
            try:
                _validate_structured_input(
                    request, input_path, forbidden, execution_deadline=deadline
                )
                snapshot = staging / "input"
                _snapshot_input(input_path, snapshot, deadline)
                _validate_structured_input(
                    request, snapshot, forbidden, execution_deadline=deadline
                )
                input_path = snapshot
            except TimeoutError:
                # An expired clock yields a never-triggered stopped session, not a fresh allowance.
                pass
            session = OpenHandsSession(
                config,
                ara_path=input_path,
                run_directory=output.parent,
                staging=staging,
                cancel=threading.Event(),
                forbidden=forbidden,
                execution_started_at=started_at,
                execution_deadline=deadline,
            )
            forbidden = session.known_credentials
            with session:
                outcome = session.run(
                    _message(request, enable_terminal=config.runtime.enable_terminal)
                )
            usage = usage_record(
                cost_usd=outcome.cost_usd,
                tokens=outcome.tokens,
                max_cost_usd=config.budget.max_cost_usd,
                wall_seconds=outcome.wall_seconds,
                stop=outcome.stop.kind,
                accounting_trusted=outcome.stop.accounting != "unresolved",
                detail=outcome.stop.detail,
                billing_mode=config.credential_safety.billing_mode,
                native_cost_estimate_usd=outcome.native_cost_estimate_usd,
            )
            limits = config.output_limits
            draft, missing = _draft(
                outcome.draft_archive, outcome.draft_problem, limits.max_report_bytes
            )
            validated = validate_structured_output(
                draft,
                outcome.stop,
                request.output_schema,
                forbidden=forbidden,
                missing_draft=missing,
            )
            support = _support(
                outcome.support_archive,
                outcome.support_problem,
                staging,
                support_path.name,
                ArchiveLimits(
                    max_files=limits.max_support_files, max_bytes=limits.max_support_bytes
                ),
                tuple(credential.encode("utf-8") for credential in forbidden),
            )
            files: tuple[ExtractedFile, ...] = ()
            if not isinstance(support, SupportRejected):
                safe = all(_safe_support_file(staging, item, forbidden) for item in support.files)
                if safe:
                    files = tuple(
                        ExtractedFile(
                            path=f"{support_path.name}/{item.path}",
                            size=item.size,
                            sha256=item.sha256,
                        )
                        for item in support.files
                    )
                else:
                    support = SupportRejected(
                        detail="supporting files contained a credential; withheld"
                    )
            if isinstance(support, SupportRejected) and validated.status == "completed":
                validated = StructuredOutput(
                    status="invalid_output",
                    response=None,
                    reason="the supporting-file archive was refused",
                    raw=validated.raw,
                )
            raw_ref = (
                None
                if validated.raw is None
                else ExtractedFile(
                    path=raw_path.name,
                    size=len(validated.raw),
                    sha256=hashlib.sha256(validated.raw).hexdigest(),
                )
            )
            result = StructuredTaskResult(
                status=validated.status,
                response=validated.response,
                reason=validated.reason,
                stop=outcome.stop.kind,
                usage=usage,
                supporting_files=files,
                raw_draft=raw_ref,
                event_log=outcome.event_log,
            )
            result, errors, published = _publish(
                result, validated.raw, staging, support_path, raw_path, output
            )
        except OSError as error:
            raise OperationalFailure(
                report_path=None,
                accounting="unknown" if usage is None else usage.accounting,
                cleanup="not_started" if session is None else session.cleanup,
                host_errors=(error,),
            ) from error
    except BaseException as error:
        failure = error
    finally:
        _settle_structured_run(
            staging,
            report_path=output if published else None,
            usage=usage,
            cleanup="not_started" if session is None else session.cleanup,
            host_errors=errors,
            failure=failure,
        )
    return result
