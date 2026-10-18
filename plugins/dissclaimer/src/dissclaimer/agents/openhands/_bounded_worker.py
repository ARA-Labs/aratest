"""Isolated owner of one native SDK Responses invocation; never a tool executor."""

from __future__ import annotations

import ctypes
import math
import os
import signal
import sys
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Final, Literal

from openhands.sdk.llm import LLM
from openhands.sdk.tool import ClientTool, ClientToolSpec
from openhands.sdk.tool.schema import Schema
from pydantic import BaseModel, Field, JsonValue, SecretStr, TypeAdapter

from aratest.persistence import canonical_json_bytes
from dissclaimer.agents.openhands._bounded import (
    BoundedResponseRequest,
    _persist_failure,
    _persist_response,
    _publish,
    _redact,
    _request_digest,
    _RequestClaim,
)

_JSON_OBJECT: Final = TypeAdapter(dict[str, JsonValue])


class InputBudgetExceeded(ValueError):
    pass


class _Dispatch(BaseModel, frozen=True, extra="forbid"):
    format_version: Literal["bounded-dispatch-v1"] = "bounded-dispatch-v1"
    request_sha256: str
    sdk_version: str
    provider: Literal["openai"] = "openai"
    api_mode: Literal["responses"] = "responses"
    model: str
    base_url: str
    input: list[dict[str, JsonValue]] | str
    instructions: str | None
    tools: list[dict[str, JsonValue]] | None
    input_bytes: int
    max_output_tokens: int
    timeout_seconds: float
    sdk_retries: Literal[0] = 0
    transport_retries: Literal[0] = 0
    prompt_caching: Literal[False] = False
    response_caching: Literal[False] = False
    auth_refresh: Literal[False] = False
    fallback: Literal[False] = False
    store: Literal[False] = False
    dispatched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class _NativeCall(BaseModel, frozen=True, extra="forbid"):
    request_sha256: str
    payload: dict[str, JsonValue]
    credential_redacted: bool


class _ExactSchemaTool(ClientTool):
    # The SDK otherwise replaces inherited names with a class-derived tool name.
    @property
    def name(self) -> str:  # type: ignore[override]
        return self.client_tool_name

    def _get_tool_schema(
        self,
        add_security_risk_prediction: bool = False,
        action_type: type[Schema] | None = None,
    ) -> dict[str, JsonValue]:
        if add_security_risk_prediction or action_type is not None:
            raise ValueError("bounded tool schemas cannot acquire SDK-only arguments")
        return _JSON_OBJECT.validate_python(self.input_schema)


def _native_tools(request: BoundedResponseRequest) -> list[ClientTool]:
    return [
        _ExactSchemaTool.from_spec(
            ClientToolSpec(
                name=tool.name,
                description=tool.description,
                parameters=tool.parameters,
            )
        )
        for tool in request.tools
    ]


def _prepare_dispatch(
    request: BoundedResponseRequest,
    llm: LLM,
    tools: list[ClientTool],
) -> _Dispatch:
    instructions, items = llm.format_messages_for_responses(list(request.messages))
    native_input: list[dict[str, JsonValue]] | str = [
        _JSON_OBJECT.validate_python(item) for item in items
    ] or ""
    native_tools = [
        _JSON_OBJECT.validate_python(tool.to_responses_tool()) for tool in tools
    ] or None
    input_bytes = len(
        canonical_json_bytes(
            {
                "input": native_input,
                "instructions": instructions,
                "tools": native_tools,
            }
        )
    )
    if input_bytes > request.max_input_bytes:
        raise InputBudgetExceeded(
            "formatted provider input, instructions and tools exceed max_input_bytes"
        )
    return _Dispatch(
        request_sha256=_request_digest(request),
        sdk_version=version("openhands-sdk"),
        model=request.model,
        base_url=request.base_url,
        input=native_input,
        instructions=instructions,
        tools=native_tools,
        input_bytes=input_bytes,
        max_output_tokens=request.max_output_tokens,
        timeout_seconds=request.timeout_seconds,
    )


def _parent_death_signal(expected_parent: int) -> None:
    # Linux is also required by the owning runtime's flock/process-group policy.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "could not install parent-death signal")
    if os.getppid() != expected_parent:
        raise RuntimeError("the request owner died before worker initialization")


def _error_evidence(error: Exception, secret: str) -> tuple[int | None, dict[str, JsonValue]]:
    chain: list[JsonValue] = []
    current: BaseException | None = error
    seen: set[int] = set()
    http_status: int | None = None
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        if isinstance(status, int) and not isinstance(status, bool):
            http_status = status
        item: dict[str, JsonValue] = {"type": type(current).__name__, "detail": str(current)}
        body = getattr(current, "body", None)
        if body is not None:
            item["body"] = str(body)
        response = getattr(current, "response", None)
        text = getattr(response, "text", None)
        if isinstance(text, str):
            item["response_text"] = text
        chain.append(item)
        current = current.__cause__ or current.__context__
    cleaned = _redact({"exceptions": chain, "http_status": http_status}, secret)
    assert isinstance(cleaned, dict)
    return http_status, cleaned


def _execute(directory: Path, parent_pid: int) -> None:
    _parent_death_signal(parent_pid)
    claim = _RequestClaim.model_validate_json((directory / "request.json").read_bytes())
    request = claim.request
    if claim.request_sha256 != _request_digest(request):
        raise ValueError("request commitment changed before dispatch")
    secret = os.environ.get(request.api_key_env, "")
    dispatched = False
    try:
        if not secret.strip():
            raise ValueError("the explicitly named credential is unset or blank")
        llm = LLM(
            model=f"openai/{request.model}",
            base_url=request.base_url,
            api_key=SecretStr(secret),
            auth_type="api_key",
            api_mode="responses",
            num_retries=0,
            caching_prompt=False,
            prompt_cache_retention=None,
            fallback_strategy=None,
            native_tool_calling=True,
            inline_image_urls=False,
            max_output_tokens=request.max_output_tokens,
            timeout=math.ceil(request.timeout_seconds),
            reasoning_effort=request.reasoning_effort,
            stream=False,
            drop_params=False,
            capability_overrides={
                "supports_responses_api": True,
                "supports_reasoning_effort": request.reasoning_effort is not None,
                "supports_prompt_cache": False,
                "supports_prompt_cache_retention": False,
            },
            log_completions=True,
        )
        llm.set_api_key_refresh_hook(None)
        tools = _native_tools(request)
        dispatch = _prepare_dispatch(request, llm, tools)

        def retain_native_call(_filename: str, data: str) -> None:
            payload = _JSON_OBJECT.validate_json(data)
            cleaned = _redact(payload, secret)
            assert isinstance(cleaned, dict)
            _publish(
                directory / "native-call.json",
                _NativeCall(
                    request_sha256=claim.request_sha256,
                    payload=cleaned,
                    credential_redacted=payload != cleaned,
                ),
            )

        llm.telemetry.set_log_completions_callback(retain_native_call)
        _publish(directory / "dispatch.json", dispatch)
        dispatched = True
        response = llm.generate(
            messages=list(request.messages),
            tools=tools or None,
            add_security_risk_prediction=False,
            store=False,
            stream=False,
            max_output_tokens=request.max_output_tokens,
            max_retries=0,
            num_retries=0,
            caching=False,
            cache={"no-cache": True, "no-store": True},
        )
        raw = _JSON_OBJECT.validate_python(response.raw_response.model_dump(mode="json"))
        _persist_response(request, directory, response.message, raw, secret=secret)
    except Exception as error:
        if (directory / "result.json").exists():
            raise
        http_status, evidence = _error_evidence(error, secret)
        call_path = directory / "native-call.json"
        response_evidence_seen = False
        if call_path.exists():
            native = _NativeCall.model_validate_json(call_path.read_bytes()).payload
            evidence["native_call"] = native
            response_evidence_seen = "response" in native or "raw_response" in native
        # A network/5xx failure is not evidence that generation never completed.
        # Only explicit client rejection or failure before dispatch is safe here.
        rejected = not dispatched or (
            http_status is not None
            and 400 <= http_status < 500
            and http_status != 408
            and not response_evidence_seen
        )
        _persist_failure(
            request,
            directory,
            status="rejected" if rejected else "uncertain",
            completion="not_completed" if rejected else "unknown",
            http_status=http_status,
            error_type=type(error).__name__,
            detail=str(error).replace(secret, "[credential redacted]") if secret else str(error),
            raw_error=evidence,
        )


def main() -> None:
    if len(sys.argv) != 3:
        raise ValueError("bounded worker requires its receipt directory and owner PID")
    _execute(Path(sys.argv[1]), int(sys.argv[2]))


if __name__ == "__main__":
    main()
