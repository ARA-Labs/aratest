"""Pure validation of actual structured-task output, without provider execution."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from dissclaimer.agents.openhands import (
    OperationalFailure,
    RequestRejected,
    SessionStop,
    StopKind,
    StructuredTaskRequest,
    StructuredTaskResult,
    usage_record,
    validate_structured_input,
    validate_structured_output,
)
from dissclaimer.agents.openhands._structured import _settle_structured_run
from pydantic import JsonValue, ValidationError


def test_valid_response_is_not_an_experiment_report() -> None:
    output = validate_structured_output(
        b'{"answer":42}',
        SessionStop(kind="finished", accounting="measured", detail="finished"),
        {
            "type": "object",
            "properties": {"answer": {"type": "integer"}},
            "required": ["answer"],
            "additionalProperties": False,
        },
    )
    assert output.status == "completed"
    assert output.response == {"answer": 42}
    assert output.reason is None
    assert output.raw == b'{"answer":42}'


@pytest.mark.parametrize(
    "draft",
    [
        b'{"answer":1,"answer":2}',
        b'{"nested":{"x":1,"x":2}}',
        b'{"answer":NaN}',
        b'{"answer":Infinity}',
        b'{"answer":1e999}',
        b"\xff",
        b'{"answer":"\\ud800"}',
        b'{"\\ud800":1}',
        b"[]",
        b"{} trailing",
        b"not JSON",
    ],
)
def test_unsafe_or_malformed_json_never_becomes_a_response(draft: bytes) -> None:
    output = validate_structured_output(
        draft,
        SessionStop(kind="finished", accounting="measured", detail="finished"),
        {"type": "object"},
    )
    assert output.status == "invalid_output"
    assert output.response is None
    assert output.reason is not None


def test_schema_mismatch_keeps_safe_raw_evidence() -> None:
    output = validate_structured_output(
        b'{"answer":"forty-two"}',
        SessionStop(kind="finished", accounting="measured", detail="finished"),
        {"type": "object", "properties": {"answer": {"type": "integer"}}},
    )
    assert output.status == "invalid_output"
    assert output.response is None
    assert output.raw == b'{"answer":"forty-two"}'


def test_stopped_run_retains_evidence_but_not_a_completed_response() -> None:
    output = validate_structured_output(
        b'{"answer":42}',
        SessionStop(kind="cost_exhausted", accounting="measured", detail="cost cap"),
        {"type": "object"},
    )
    assert output.status == "stopped"
    assert output.response is None
    assert output.raw == b'{"answer":42}'


@pytest.mark.parametrize(
    "draft",
    [
        b'{"key":"private-key"}',
        b'{"private-key":1}',
        b'{"key":"\\u0070rivate-key"}',
        b'{"key":"\\u0070rivate-key",',
        b'{"key":"private-key","key":"clean"}',
        b'{"key":"ephemeral-server-key"}',
        b'{"key":"\\ud83d\\udd11"}',
    ],
)
@pytest.mark.parametrize("kind", ["finished", "cancelled"])
def test_credentials_are_withheld_from_response_and_raw_evidence(
    draft: bytes, kind: StopKind
) -> None:
    forbidden = ("private-key", "ephemeral-server-key", "\U0001f511")
    output = validate_structured_output(
        draft,
        SessionStop(kind=kind, accounting="measured", detail="private-key"),
        {"type": "object"},
        forbidden=forbidden,
    )
    assert output.status == ("invalid_output" if kind == "finished" else "stopped")
    assert output.response is None
    assert output.raw is None
    assert not any(secret in output.model_dump_json() for secret in forbidden)


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "unknown"},
        {"$ref": "https://example.org/schema"},
        {"$ref": "#/$defs/missing"},
        {"$dynamicRef": "https://example.org/schema"},
        {
            "$defs": {"x": {"$id": "https://example.org/schema", "type": "object"}},
            "$ref": "#/$defs/x",
        },
    ],
)
def test_request_rejects_invalid_or_unresolvable_schema_before_execution(
    schema: dict[str, JsonValue],
) -> None:
    with pytest.raises(ValidationError):
        StructuredTaskRequest(
            task="Answer the question",
            input_path=Path("/input"),
            output_path=Path("/output/result.json"),
            output_schema=schema,
        )


@pytest.mark.parametrize(
    ("draft", "schema", "expected"),
    [
        (
            b'{"answer":42}',
            {"$defs": {"response": {"type": "object"}}, "$ref": "#/$defs/response"},
            {"answer": 42},
        ),
        (
            b'{"answer":42}',
            {
                "type": "object",
                "$defs": {"tuple": {"type": "array", "prefixItems": [{"type": "integer"}]}},
                "properties": {"answer": {"$ref": "#/$defs/tuple/prefixItems/0"}},
            },
            {"answer": 42},
        ),
        (
            b'{"$id":"paper-id"}',
            {
                "type": "object",
                "properties": {"$id": {"type": "string"}},
                "required": ["$id"],
                "additionalProperties": False,
            },
            {"$id": "paper-id"},
        ),
        (
            b'{"$ref":"https://example.org/literal"}',
            {"const": {"$ref": "https://example.org/literal"}},
            {"$ref": "https://example.org/literal"},
        ),
    ],
    ids=[
        "local-definition",
        "pointer-into-prefix-items",
        "dollar-property-name-is-not-a-keyword",
        "ref-inside-const-is-data",
    ],
)
def test_local_references_resolve_and_dollar_names_in_data_stay_data(
    draft: bytes, schema: dict[str, JsonValue], expected: dict[str, JsonValue]
) -> None:
    output = validate_structured_output(
        draft,
        SessionStop(kind="finished", accounting="measured", detail="finished"),
        schema,
    )
    assert output.status == "completed"
    assert output.response == expected


def test_serialized_output_never_embeds_raw_draft() -> None:
    output = validate_structured_output(
        b'{"answer":42}',
        SessionStop(kind="finished", accounting="measured", detail="finished"),
        {"type": "object"},
    )
    assert "raw" not in output.model_dump()


def test_missing_draft_is_explicitly_invalid() -> None:
    output = validate_structured_output(
        None,
        SessionStop(kind="finished", accounting="measured", detail="finished"),
        {"type": "object"},
    )
    assert output.status == "invalid_output"
    assert output.response is None
    assert output.raw is None


def test_request_rejects_an_empty_task() -> None:
    with pytest.raises(ValidationError):
        StructuredTaskRequest(
            task=" ",
            input_path=Path("/input"),
            output_path=Path("/output/result.json"),
            output_schema={"type": "object"},
        )


@pytest.mark.parametrize(
    ("task", "description", "source_bytes"),
    [
        ("private-key", "response", b"ordinary source"),
        ("Extract claims", "private-key", b"ordinary source"),
        ("Extract claims", "response", b"private-key"),
        ("Extract claims", "response", b'{"key":"\\u0070rivate-key"}'),
        ("Extract claims", "response", b"x" * 65531 + b"\\u0070rivate-key"),
    ],
    ids=["task", "schema", "source", "escaped-source", "source-across-read-chunks"],
)
def test_preflight_rejects_execution_key_before_model_execution(
    task: str, description: str, source_bytes: bytes
) -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        source = root / "input"
        source.mkdir()
        output = root / "run"
        output.mkdir()
        (source / "paper.txt").write_bytes(source_bytes)
        request = StructuredTaskRequest(
            task=task,
            input_path=source,
            output_path=output / "result.json",
            output_schema={"type": "object", "description": description},
        )
        with pytest.raises(RequestRejected):
            validate_structured_input(request, forbidden=("private-key",))
        assert not request.output_path.exists()


@pytest.mark.parametrize(
    "filename", [".env", ".env.local", "credentials.json", "id_rsa", "key.pem"]
)
def test_preflight_refuses_documented_credential_artifacts(filename: str) -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        source = root / "input"
        source.mkdir()
        output = root / "run"
        output.mkdir()
        (source / filename).write_text("content", encoding="utf-8")
        request = StructuredTaskRequest(
            task="Extract claims",
            input_path=source,
            output_path=output / "result.json",
            output_schema={"type": "object"},
        )
        with pytest.raises(RequestRejected):
            validate_structured_input(request, forbidden=("private-key",))


def test_preflight_refuses_unreadable_source_symlink_without_following_it() -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        source = root / "input"
        source.mkdir()
        output = root / "run"
        output.mkdir()
        (source / "paper.txt").symlink_to(root / "absent")
        request = StructuredTaskRequest(
            task="Extract claims",
            input_path=source,
            output_path=output / "result.json",
            output_schema={"type": "object"},
        )
        with pytest.raises(RequestRejected):
            validate_structured_input(request, forbidden=("private-key",))


def test_preflight_accepts_safe_real_source_without_publishing() -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        source = root / "input"
        source.mkdir()
        output = root / "run"
        output.mkdir()
        (source / "paper.txt").write_text("A source-grounded obligation.", encoding="utf-8")
        request = StructuredTaskRequest(
            task="Extract claims",
            input_path=source,
            output_path=output / "result.json",
            output_schema={"type": "object"},
        )
        validate_structured_input(request, forbidden=("private-key",))
        assert not request.output_path.exists()


def test_staging_cleanup_failure_keeps_known_cost_and_published_path() -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        staging = root / "not-a-directory"
        staging.write_bytes(b"unfiltered archive")
        published = root / "result.json"
        published.write_bytes(b"{}")
        usage = usage_record(
            cost_usd=0.25,
            tokens=10,
            max_cost_usd=1,
            wall_seconds=1,
            stop="finished",
            accounting_trusted=True,
        )
        with pytest.raises(OperationalFailure) as raised:
            _settle_structured_run(
                staging,
                report_path=published,
                usage=usage,
                cleanup="removed",
                host_errors=(),
                failure=None,
            )
        assert raised.value.report_path == published
        assert raised.value.accounting == "measured"
        assert raised.value.cleanup == "removed"
        assert any(isinstance(error, OSError) for error in raised.value.host_errors)


def test_staging_failure_preserves_prior_operational_error() -> None:
    with TemporaryDirectory() as temporary:
        staging = Path(temporary) / "not-a-directory"
        staging.write_bytes(b"unfiltered archive")
        prior = OSError("prior persistence failure")
        failure = OperationalFailure(
            report_path=None, accounting="unknown", cleanup="unresolved", host_errors=(prior,)
        )
        with pytest.raises(OperationalFailure) as raised:
            _settle_structured_run(
                staging,
                report_path=None,
                usage=None,
                cleanup="unresolved",
                host_errors=(),
                failure=failure,
            )
        assert raised.value.accounting == "unknown"
        assert raised.value.cleanup == "unresolved"
        assert prior in raised.value.host_errors
        assert len(raised.value.host_errors) == 2
        assert raised.value.__cause__ is failure


def test_successful_staging_cleanup_preserves_prior_unexpected_exception() -> None:
    with TemporaryDirectory() as temporary:
        staging = Path(temporary) / "staging"
        staging.mkdir()
        prior = ValueError("invalid state")
        with pytest.raises(ValueError) as raised:
            _settle_structured_run(
                staging,
                report_path=None,
                usage=None,
                cleanup="removed",
                host_errors=(),
                failure=prior,
            )
        assert raised.value is prior
        assert not staging.exists()


@pytest.mark.parametrize("trusted", [True, False])
def test_subscription_final_accounting_controls_completion_and_settlement(trusted: bool) -> None:
    usage = usage_record(
        cost_usd=None,
        native_cost_estimate_usd=4.0,
        tokens=1200 if trusted else None,
        max_cost_usd=None,
        wall_seconds=1.0,
        stop="finished",
        accounting_trusted=trusted,
        billing_mode="subscription",
    )
    validated = validate_structured_output(
        b'{"answer":42}',
        SessionStop(
            kind="finished",
            accounting="subscription" if trusted else "unresolved",
            detail="native final accounting",
        ),
        {"type": "object", "properties": {"answer": {"type": "integer"}}},
    )
    result = StructuredTaskResult(
        status=validated.status,
        response=validated.response,
        reason=validated.reason,
        stop="finished",
        usage=usage,
    )
    restored = StructuredTaskResult.model_validate_json(result.model_dump_json())
    assert restored.status == ("completed" if trusted else "invalid_output")
    assert restored.usage.accounting == ("subscription" if trusted else "unknown")
    assert restored.usage.tokens == (1200 if trusted else None)
    assert restored.usage.cost_usd is None
    assert restored.usage.native_cost_estimate_usd == 4.0
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        staging = root / "staging"
        staging.mkdir()
        published = root / "result.json"
        published.write_text(restored.model_dump_json(), encoding="utf-8")
        if trusted:
            _settle_structured_run(
                staging,
                report_path=published,
                usage=restored.usage,
                cleanup="removed",
                host_errors=(),
                failure=None,
            )
        else:
            with pytest.raises(OperationalFailure) as raised:
                _settle_structured_run(
                    staging,
                    report_path=published,
                    usage=restored.usage,
                    cleanup="removed",
                    host_errors=(),
                    failure=None,
                )
            assert raised.value.accounting == "unknown"
            assert raised.value.report_path == published
        assert not staging.exists()


def test_subscription_cleanup_failure_keeps_its_accounting_basis() -> None:
    usage = usage_record(
        cost_usd=None,
        tokens=1200,
        max_cost_usd=None,
        wall_seconds=1.0,
        stop="finished",
        accounting_trusted=True,
        billing_mode="subscription",
    )
    with TemporaryDirectory() as temporary:
        staging = Path(temporary) / "staging"
        staging.mkdir()
        with pytest.raises(OperationalFailure) as raised:
            _settle_structured_run(
                staging,
                report_path=None,
                usage=usage,
                cleanup="unresolved",
                host_errors=(),
                failure=None,
            )
        assert raised.value.accounting == "subscription"
        assert raised.value.cleanup == "unresolved"
