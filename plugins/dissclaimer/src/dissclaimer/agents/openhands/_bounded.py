"""One stateless native Responses request, with an exclusive durable attempt journal.

A receipt directory belongs to exactly one request identity and payload. Once claimed,
no invocation of this API dispatches it again, including after process death. A missing
terminal receipt means unknown completion, not permission to retry. This runtime does
not execute tools, create a conversation, or interpret the assistant's answer.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from openhands.sdk.llm import Message
from pydantic import BaseModel, Field, JsonValue, StrictInt, StrictStr, model_validator

from aratest.persistence import atomic_publish_exclusive, canonical_json_bytes, fsync_directory
from dissclaimer.agents.openhands._config import PositiveSeconds, Text, _https_endpoint

BoundedResponseStatus = Literal["completed", "incomplete", "rejected", "failed", "uncertain"]
BoundedCompletion = Literal["completed", "not_completed", "unknown"]
type _NonnegativeInt = Annotated[StrictInt, Field(ge=0)]
type _PositiveInt = Annotated[StrictInt, Field(gt=0)]
_ENV_CHARACTERS: Final = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_"
)


class BoundedToolDefinition(BaseModel, frozen=True, extra="forbid"):
    """An explicitly supplied function schema; execution belongs entirely to the caller.

    Native requests preserve this exact parameter schema without SDK-added
    arguments. The dispatch receipt retains the same schema sent to the provider.
    """

    name: Text
    description: StrictStr
    parameters: dict[str, JsonValue]

    @model_validator(mode="after")
    def _object_schema(self) -> Self:
        if self.parameters.get("type") != "object":
            raise ValueError("function parameters must be an object schema")
        return self


class BoundedResponseRequest(BaseModel, frozen=True, extra="forbid"):
    """An explicit OpenAI-compatible Responses request with no environment defaults.

    ``base_url`` is the API root, not the /responses resource. ``model`` is the
    provider model name, without a LiteLLM routing prefix. Only the named API-key
    environment variable is read. OAuth refresh and subscription-mode parameter
    dropping are deliberately unavailable. ``max_input_bytes`` bounds both the
    caller's serialized messages/tools and the SDK-formatted UTF-8 JSON object
    containing ``input``, ``instructions`` and ``tools``, including native schema
    additions. It is not a guessed token count. The provider receives
    ``max_output_tokens``; its actual reported usage remains evidence.
    """

    request_id: Text
    model: Text
    base_url: Text
    api_key_env: Text
    messages: Annotated[tuple[Message, ...], Field(min_length=1)]
    tools: tuple[BoundedToolDefinition, ...] = ()
    max_output_tokens: Annotated[int, Field(ge=16)]
    max_input_bytes: _PositiveInt
    timeout_seconds: PositiveSeconds
    reasoning_effort: Text | None = None

    @model_validator(mode="after")
    def _explicit_settings(self) -> Self:
        _https_endpoint(self.base_url)
        if "/" in self.model:
            raise ValueError("model must not contain an SDK provider routing prefix")
        if not set(self.api_key_env) <= _ENV_CHARACTERS or self.api_key_env[0].isdigit():
            raise ValueError("api_key_env must name an environment variable")
        if len({tool.name for tool in self.tools}) != len(self.tools):
            raise ValueError("tool names must be unique")
        for message in self.messages:
            if any(content.type != "text" for content in message.content):
                raise ValueError(
                    "bounded requests accept text content only; no implicit asset fetches"
                )
        return self


class BoundedResponseUsage(BaseModel, frozen=True, extra="forbid"):
    """Provider-reported usage only; absent counters are never replaced with zero."""

    input_tokens: _NonnegativeInt | None = None
    output_tokens: _NonnegativeInt | None = None
    total_tokens: _NonnegativeInt | None = None
    cached_input_tokens: _NonnegativeInt | None = None
    reasoning_tokens: _NonnegativeInt | None = None


class BoundedResponseResult(BaseModel, frozen=True, extra="forbid"):
    """Terminal or currently uncertain outcome; never an authorization to redispatch."""

    request_id: str
    request_sha256: str
    status: BoundedResponseStatus
    completion: BoundedCompletion
    message: Message | None = None
    raw_response: dict[str, JsonValue] | None = None
    response_model: str | None = None
    response_id: str | None = None
    usage: BoundedResponseUsage | None = None
    http_status: int | None = None
    error_type: str | None = None
    error_detail: str | None = None
    receipt_path: Path
    raw_attempt_path: Path | None = None
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class _RequestClaim(BaseModel, frozen=True, extra="forbid"):
    format_version: Literal["bounded-request-v1"] = "bounded-request-v1"
    request_sha256: str
    request: BoundedResponseRequest
    claimed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class _RawAttempt(BaseModel, frozen=True, extra="forbid"):
    format_version: Literal["bounded-raw-attempt-v1"] = "bounded-raw-attempt-v1"
    request_sha256: str
    kind: Literal["response", "error"]
    payload: dict[str, JsonValue]
    credential_redacted: bool = False
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def _force_directory_sync(directory: Path | int) -> None:
    fsync_directory(directory, _durability_barrier=os.fsync)


def _publish(path: Path, model: BaseModel) -> None:
    atomic_publish_exclusive(
        path,
        model.model_dump_json(indent=2).encode("utf-8"),
        _durability_barrier=os.fsync,
        _directory_barrier=_force_directory_sync,
    )


def _request_digest(request: BoundedResponseRequest) -> str:
    return hashlib.sha256(canonical_json_bytes(request.model_dump(mode="json"))).hexdigest()


def _claim_request(request: BoundedResponseRequest, directory: Path) -> None:
    _publish(
        directory / "request.json",
        _RequestClaim(
            request_sha256=_request_digest(request),
            request=request,
        ),
    )


def _input_bytes(request: BoundedResponseRequest) -> int:
    return len(
        canonical_json_bytes(
            {
                "messages": [message.model_dump(mode="json") for message in request.messages],
                "tools": [tool.model_dump(mode="json") for tool in request.tools],
            }
        )
    )


def _validate_claim(request: BoundedResponseRequest, directory: Path) -> None:
    claim = _RequestClaim.model_validate_json((directory / "request.json").read_bytes())
    if claim.request_sha256 != _request_digest(request):
        raise ValueError("the receipt directory already belongs to a different request")
    if _request_digest(claim.request) != claim.request_sha256:
        raise ValueError("the recorded request does not match its commitment")


def _terminal(request: BoundedResponseRequest, directory: Path) -> BoundedResponseResult | None:
    path = directory / "result.json"
    if not path.exists():
        return None
    result = BoundedResponseResult.model_validate_json(path.read_bytes())
    if result.request_sha256 != _request_digest(request) or result.request_id != request.request_id:
        raise ValueError("terminal receipt does not belong to the requested payload")
    return result


def _usage(raw: dict[str, JsonValue]) -> BoundedResponseUsage | None:
    value = raw.get("usage")
    if not isinstance(value, dict):
        return None
    input_details = value.get("input_tokens_details")
    output_details = value.get("output_tokens_details")
    return BoundedResponseUsage.model_validate(
        {
            "input_tokens": value.get("input_tokens"),
            "output_tokens": value.get("output_tokens"),
            "total_tokens": value.get("total_tokens"),
            "cached_input_tokens": input_details.get("cached_tokens")
            if isinstance(input_details, dict)
            else None,
            "reasoning_tokens": output_details.get("reasoning_tokens")
            if isinstance(output_details, dict)
            else None,
        }
    )


def _redact(value: JsonValue, secret: str) -> JsonValue:
    if isinstance(value, str):
        return value.replace(secret, "[credential redacted]") if secret else value
    if isinstance(value, list):
        return [_redact(item, secret) for item in value]
    if isinstance(value, dict):
        return {
            key.replace(secret, "[credential redacted]") if secret else key: _redact(item, secret)
            for key, item in value.items()
        }
    return value


def _persist_response(
    request: BoundedResponseRequest,
    directory: Path,
    message: Message,
    raw: dict[str, JsonValue],
    *,
    secret: str,
) -> BoundedResponseResult:
    cleaned = _redact(raw, secret)
    assert isinstance(cleaned, dict)
    redacted = cleaned != raw or bool(secret and secret in message.model_dump_json())
    raw_path = directory / "raw-attempt.json"
    _publish(
        raw_path,
        _RawAttempt(
            request_sha256=_request_digest(request),
            kind="response",
            payload=cleaned,
            credential_redacted=redacted,
        ),
    )
    provider_status = raw.get("status")
    status: BoundedResponseStatus
    completion: BoundedCompletion
    if provider_status == "completed":
        status, completion = "completed", "completed"
    elif provider_status == "incomplete":
        status, completion = "incomplete", "not_completed"
    elif provider_status in ("failed", "cancelled"):
        status, completion = "failed", "not_completed"
    else:
        status, completion = "uncertain", "unknown"
    error_type: str | None = None
    error_detail: str | None = None
    try:
        usage = _usage(raw)
    except ValueError as error:
        usage = None
        status = "failed"
        error_type, error_detail = (
            type(error).__name__,
            "provider usage is invalid; raw evidence retained",
        )
    if redacted:
        status = "failed"
        error_type, error_detail = (
            "CredentialInResponse",
            "provider output contained the credential",
        )
    if (
        usage is not None
        and usage.output_tokens is not None
        and usage.output_tokens > request.max_output_tokens
    ):
        status = "failed"
        error_type, error_detail = (
            "OutputBudgetExceeded",
            "provider reported output above its requested token cap",
        )
    response_model = cleaned.get("model")
    response_id = cleaned.get("id")
    result = BoundedResponseResult(
        request_id=request.request_id,
        request_sha256=_request_digest(request),
        status=status,
        completion=completion,
        message=None if redacted else message,
        raw_response=cleaned,
        response_model=response_model if isinstance(response_model, str) else None,
        response_id=response_id if isinstance(response_id, str) else None,
        usage=usage,
        error_type=error_type,
        error_detail=error_detail,
        receipt_path=directory / "result.json",
        raw_attempt_path=raw_path,
    )
    _publish(result.receipt_path, result)
    return result


def _persist_failure(
    request: BoundedResponseRequest,
    directory: Path,
    *,
    status: BoundedResponseStatus,
    completion: BoundedCompletion,
    error_type: str,
    detail: str,
    http_status: int | None = None,
    raw_error: dict[str, JsonValue] | None = None,
) -> BoundedResponseResult:
    raw_path = directory / "raw-attempt.json"
    if not raw_path.exists():
        _publish(
            raw_path,
            _RawAttempt(
                request_sha256=_request_digest(request),
                kind="error",
                payload=raw_error
                or {"type": error_type, "detail": detail, "http_status": http_status},
            ),
        )
    result = BoundedResponseResult(
        request_id=request.request_id,
        request_sha256=_request_digest(request),
        status=status,
        completion=completion,
        http_status=http_status,
        error_type=error_type,
        error_detail=detail,
        receipt_path=directory / "result.json",
        raw_attempt_path=raw_path,
    )
    _publish(result.receipt_path, result)
    return result


def _uncertain(request: BoundedResponseRequest, directory: Path) -> BoundedResponseResult:
    return _persist_failure(
        request,
        directory,
        status="uncertain",
        completion="unknown",
        error_type="InterruptedAttempt",
        detail="a claimed request has no terminal receipt; it will not be resent",
    )


def _stop_worker(process: subprocess.Popen[bytes]) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def run_bounded_response(
    request: BoundedResponseRequest,
    *,
    receipt_directory: Path,
) -> BoundedResponseResult:
    """Dispatch at most once, or return the durable outcome of an earlier attempt.

    The timeout includes worker startup, SDK setup, and the request. The worker
    is terminated at that deadline; timeout and interrupted dispatches remain
    uncertain forever for this identity. A concurrently owned directory is
    reported uncertain without modifying its owner's journal, or raises
    ``BlockingIOError`` if its owner has not yet published a claim. Do not remove
    journals or reuse a new directory to retry an uncertain request.
    """

    request = BoundedResponseRequest.model_validate_json(request.model_dump_json())
    missing_directories: list[Path] = []
    ancestor = receipt_directory.absolute()
    while not ancestor.exists():
        missing_directories.append(ancestor)
        ancestor = ancestor.parent
    receipt_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = receipt_directory.resolve(strict=True)
    for created in reversed(missing_directories):
        _force_directory_sync(created.parent)
    _force_directory_sync(directory.parent)
    with (directory / "owner.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not (directory / "request.json").exists():
                raise
            _validate_claim(request, directory)
            completed = _terminal(request, directory)
            if completed is not None:
                return completed
            return BoundedResponseResult(
                request_id=request.request_id,
                request_sha256=_request_digest(request),
                status="uncertain",
                completion="unknown",
                error_type="AttemptInProgress",
                error_detail="another process owns the request directory; no request was sent here",
                receipt_path=directory / "request.json",
            )
        if (directory / "request.json").exists():
            _validate_claim(request, directory)
            completed = _terminal(request, directory)
            return completed if completed is not None else _uncertain(request, directory)
        _claim_request(request, directory)
        if _input_bytes(request) > request.max_input_bytes:
            return _persist_failure(
                request,
                directory,
                status="rejected",
                completion="not_completed",
                error_type="InputBudgetExceeded",
                detail="serialized input exceeds max_input_bytes",
            )
        if not os.environ.get(request.api_key_env, "").strip():
            return _persist_failure(
                request,
                directory,
                status="rejected",
                completion="not_completed",
                error_type="MissingCredential",
                detail="the explicitly named credential is unset or blank",
            )
        started = time.monotonic()
        try:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "dissclaimer.agents.openhands._bounded_worker",
                    str(directory),
                    str(os.getpid()),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as error:
            return _persist_failure(
                request,
                directory,
                status="failed",
                completion="not_completed",
                error_type=type(error).__name__,
                detail="the native worker could not be started",
            )
        try:
            process.wait(timeout=max(0.0, request.timeout_seconds - (time.monotonic() - started)))
        except subprocess.TimeoutExpired:
            _stop_worker(process)
            completed = _terminal(request, directory)
            if completed is not None:
                return completed
            return _persist_failure(
                request,
                directory,
                status="uncertain",
                completion="unknown",
                error_type="RequestDeadlineExceeded",
                detail="the worker was killed at the absolute deadline",
            )
        except BaseException:
            _stop_worker(process)
            if _terminal(request, directory) is None:
                _uncertain(request, directory)
            raise
        completed = _terminal(request, directory)
        if completed is not None:
            return completed
        return _persist_failure(
            request,
            directory,
            status="uncertain",
            completion="unknown",
            error_type="WorkerExited",
            detail=f"native worker exited with status {process.returncode} without a terminal receipt",
        )
