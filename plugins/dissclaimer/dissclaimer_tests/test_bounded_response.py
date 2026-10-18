"""Bounded request journals and native-output handling, without inference calls."""

from __future__ import annotations

import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from dissclaimer.agents.openhands import (
    BoundedResponseRequest,
    BoundedToolDefinition,
    run_bounded_response,
)
from dissclaimer.agents.openhands._bounded import (
    _claim_request,
    _persist_response,
    _request_digest,
)
from dissclaimer.agents.openhands._bounded_worker import _native_tools, _prepare_dispatch
from jsonschema import Draft202012Validator
from openhands.sdk.llm import LLM, Message, MessageToolCall, TextContent
from pydantic import JsonValue, TypeAdapter, ValidationError


def test_missing_credential_is_durable_and_cannot_be_redispatched() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        request = BoundedResponseRequest(
            request_id="missing-credential",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="DISSCLAIMER_TEST_CREDENTIAL_NOT_CONFIGURED_761958",
            messages=(Message(role="user", content=[TextContent(text="Add 1 and 2")]),),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )
        first = run_bounded_response(request, receipt_directory=directory)
        resumed = run_bounded_response(request, receipt_directory=directory)
        assert first.status == "rejected"
        assert first.completion == "not_completed"
        assert first.raw_attempt_path is not None
        assert first.raw_attempt_path.is_file()
        assert resumed == first


def test_interrupted_claim_is_uncertain_and_never_restarted() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        request = BoundedResponseRequest(
            request_id="interrupted",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="DISSCLAIMER_TEST_CREDENTIAL_NOT_CONFIGURED_761958",
            messages=(Message(role="user", content=[TextContent(text="Answer once")]),),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )
        _claim_request(request, directory)
        first = run_bounded_response(request, receipt_directory=directory)
        second = run_bounded_response(request, receipt_directory=directory)
        assert first.status == "uncertain"
        assert first.completion == "unknown"
        assert second == first
        assert first.receipt_path.is_file()
        assert not (directory / "dispatch.json").exists()


def test_completed_native_tool_call_survives_resume() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        request = BoundedResponseRequest(
            request_id="one-tool-call",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="DISSCLAIMER_TEST_CREDENTIAL_NOT_CONFIGURED_761958",
            messages=(Message(role="user", content=[TextContent(text="Add 2 and 3")]),),
            tools=(
                BoundedToolDefinition(
                    name="addition",
                    description="Add two integers",
                    parameters={
                        "type": "object",
                        "properties": {"left": {"type": "integer"}, "right": {"type": "integer"}},
                        "required": ["left", "right"],
                        "additionalProperties": False,
                    },
                ),
            ),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )
        _claim_request(request, directory)
        message = Message(
            role="assistant",
            content=[],
            tool_calls=[
                MessageToolCall(
                    id="call-1",
                    name="addition",
                    arguments='{"left":2,"right":3}',
                    origin="responses",
                )
            ],
        )
        first = _persist_response(
            request,
            directory,
            message,
            {
                "id": "response-1",
                "status": "completed",
                "model": "gpt-6-luna",
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call-1",
                        "name": "addition",
                        "arguments": '{"left":2,"right":3}',
                    }
                ],
                "usage": {
                    "input_tokens": 12,
                    "output_tokens": 9,
                    "total_tokens": 21,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 2},
                },
            },
            secret="unused-secret",
        )
        resumed = run_bounded_response(request, receipt_directory=directory)
        assert resumed == first
        assert resumed.message == message
        assert resumed.usage is not None
        assert resumed.usage.total_tokens == 21
        assert resumed.usage.reasoning_tokens == 2
        assert resumed.completion == "completed"
        assert resumed.response_model == "gpt-6-luna"
        assert resumed.response_id == "response-1"


def test_same_identity_cannot_resume_different_prompt() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        request = BoundedResponseRequest(
            request_id="stable-identity",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="DISSCLAIMER_TEST_CREDENTIAL_NOT_CONFIGURED_761958",
            messages=(Message(role="user", content=[TextContent(text="First prompt")]),),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )
        _claim_request(request, directory)
        different = request.model_copy(
            update={
                "messages": (Message(role="user", content=[TextContent(text="Other prompt")]),),
            }
        )
        assert _request_digest(request) != _request_digest(different)
        with pytest.raises(ValueError):
            run_bounded_response(different, receipt_directory=directory)


def test_input_budget_rejects_before_claim_or_dispatch() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        request = BoundedResponseRequest(
            request_id="over-budget",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="UNUSED_CREDENTIAL",
            messages=(Message(role="user", content=[TextContent(text="A" * 200)]),),
            max_output_tokens=64,
            max_input_bytes=10,
            timeout_seconds=10,
        )
        result = run_bounded_response(request, receipt_directory=directory)
        assert result.status == "rejected"
        assert result.completion == "not_completed"
        assert not (directory / "dispatch.json").exists()


@pytest.mark.parametrize(
    "provider_status,expected", [("incomplete", "incomplete"), ("in_progress", "uncertain")]
)
def test_noncompleted_native_status_is_not_promoted(provider_status: str, expected: str) -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        request = BoundedResponseRequest(
            request_id="noncompleted",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="UNUSED_CREDENTIAL",
            messages=(Message(role="user", content=[TextContent(text="Answer")]),),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )
        _claim_request(request, directory)
        result = _persist_response(
            request,
            directory,
            Message(
                role="assistant",
                content=[TextContent(text="Partial")],
            ),
            {"id": "response-2", "status": provider_status, "output": []},
            secret="unused",
        )
        assert result.status == expected
        assert result.completion != "completed"
        assert result.usage is None
        assert run_bounded_response(request, receipt_directory=directory) == result


def test_invalid_endpoint_and_duplicate_tools_are_rejected() -> None:
    with pytest.raises(ValidationError):
        BoundedResponseRequest(
            request_id="unsafe-endpoint",
            model="gpt-6-luna",
            base_url="http://example.invalid/v1",
            api_key_env="UNUSED_CREDENTIAL",
            messages=(Message(role="user", content=[TextContent(text="Answer")]),),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )
    tool = BoundedToolDefinition(name="add", description="Add", parameters={"type": "object"})
    with pytest.raises(ValidationError):
        BoundedResponseRequest(
            request_id="duplicate-tools",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="UNUSED_CREDENTIAL",
            messages=(Message(role="user", content=[TextContent(text="Answer")]),),
            tools=(tool, tool),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )


def test_native_schema_conversion_exposes_only_explicit_tools() -> None:
    request = BoundedResponseRequest(
        request_id="native-tools",
        model="gpt-6-luna",
        base_url="https://example.invalid/v1",
        api_key_env="UNUSED_CREDENTIAL",
        messages=(Message(role="user", content=[TextContent(text="Answer")]),),
        max_output_tokens=64,
        max_input_bytes=4096,
        timeout_seconds=10,
    )
    assert _native_tools(request) == []
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"value": {"type": "integer", "minimum": 0}},
        "required": ["value"],
        "additionalProperties": False,
    }
    explicit = request.model_copy(
        update={
            "tools": (
                BoundedToolDefinition(
                    name="double", description="Double a value", parameters=schema
                ),
            )
        }
    )
    tools = _native_tools(explicit)
    assert [tool.name for tool in tools] == ["double"]
    native_schema = TypeAdapter(dict[str, JsonValue]).validate_python(
        tools[0].to_responses_tool()["parameters"],
    )
    properties = native_schema["properties"]
    assert isinstance(properties, dict)
    assert properties["value"] == {"type": "integer", "minimum": 0}
    assert native_schema["additionalProperties"] is False


def test_provider_output_above_token_cap_is_retained_but_failed() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        request = BoundedResponseRequest(
            request_id="provider-overrun",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="UNUSED_CREDENTIAL",
            messages=(Message(role="user", content=[TextContent(text="Answer")]),),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )
        _claim_request(request, directory)
        result = _persist_response(
            request,
            directory,
            Message(role="assistant", content=[TextContent(text="Answer")]),
            {"status": "completed", "usage": {"input_tokens": 10, "output_tokens": 65}},
            secret="not-in-the-output",
        )
        assert result.status == "failed"
        assert result.completion == "completed"
        assert result.usage is not None
        assert result.usage.output_tokens == 65
        assert run_bounded_response(request, receipt_directory=directory) == result


def test_credential_echo_is_withheld_from_native_message_and_receipts() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        request = BoundedResponseRequest(
            request_id="secret-echo",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="UNUSED_CREDENTIAL",
            messages=(Message(role="user", content=[TextContent(text="Answer")]),),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )
        _claim_request(request, directory)
        result = _persist_response(
            request,
            directory,
            Message(
                role="assistant",
                content=[TextContent(text="private-credential")],
            ),
            {"status": "completed", "output": [{"text": "private-credential"}]},
            secret="private-credential",
        )
        assert result.status == "failed"
        assert result.completion == "completed"
        assert result.message is None
        assert result.raw_attempt_path is not None
        assert "private-credential" not in result.raw_attempt_path.read_text()
        assert "private-credential" not in result.receipt_path.read_text()


def test_concurrent_owner_does_not_create_another_attempt() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        request = BoundedResponseRequest(
            request_id="active-owner",
            model="gpt-6-luna",
            base_url="https://example.invalid/v1",
            api_key_env="UNUSED_CREDENTIAL",
            messages=(Message(role="user", content=[TextContent(text="Answer")]),),
            max_output_tokens=64,
            max_input_bytes=4096,
            timeout_seconds=10,
        )
        _claim_request(request, directory)
        with (directory / "owner.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = run_bounded_response(request, receipt_directory=directory)
            assert result.status == "uncertain"
            assert result.completion == "unknown"
            assert not (directory / "result.json").exists()
            assert not (directory / "dispatch.json").exists()
        resumed = run_bounded_response(request, receipt_directory=directory)
        assert resumed.completion == "unknown"
        assert resumed.receipt_path.is_file()


def test_formatted_input_limit_includes_native_schema_additions() -> None:
    request = BoundedResponseRequest(
        request_id="formatted-input",
        model="gpt-6-luna",
        base_url="https://example.invalid/v1",
        api_key_env="UNUSED_CREDENTIAL",
        messages=(
            Message(role="system", content=[TextContent(text="Use supplied tools only")]),
            Message(role="user", content=[TextContent(text="Double 3")]),
        ),
        tools=(
            BoundedToolDefinition(
                name="budget_double",
                description="Double an integer",
                parameters={
                    "type": "object",
                    "properties": {"value": {"type": "integer"}},
                    "required": ["value"],
                    "additionalProperties": False,
                },
            ),
        ),
        max_output_tokens=64,
        max_input_bytes=100_000,
        timeout_seconds=10,
    )
    llm = LLM(
        model="openai/gpt-6-luna",
        base_url=request.base_url,
        api_mode="responses",
        num_retries=0,
        caching_prompt=False,
        inline_image_urls=False,
    )
    tools = _native_tools(request)
    dispatch = _prepare_dispatch(request, llm, tools)
    assert dispatch.tools is not None
    validator = Draft202012Validator(tools[0].to_responses_tool()["parameters"])
    assert validator.is_valid({"value": 3})
    assert not validator.is_valid({"value": 3, "summary": "undeclared SDK metadata"})
    exact = request.model_copy(update={"max_input_bytes": dispatch.input_bytes})
    assert _prepare_dispatch(exact, llm, tools).input_bytes == dispatch.input_bytes
    too_small = request.model_copy(update={"max_input_bytes": dispatch.input_bytes - 1})
    with pytest.raises(ValueError):
        _prepare_dispatch(too_small, llm, tools)
