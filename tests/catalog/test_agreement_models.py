"""Saved input registrations reject aliases, altered payloads and unusable contracts."""

from __future__ import annotations

from typing import Literal

import pytest
from pydantic import JsonValue, ValidationError

from aratest.catalog.agreement import (
    AbsoluteComparison,
    AgreementDomain,
    AgreementInput,
    ComputationIdentity,
    DomainCoverage,
    TensorSnapshot,
    agreement_digest,
)


@pytest.mark.parametrize(
    ("shape", "dtype", "data_hex"),
    [
        ([True], "bool", "00"),
        ([-1], "float64", ""),
        ([1.0], "float64", "0000000000000000"),
        ([1], "float32", "00000000AA"),
        ([1], "float32", "00 00 00 00"),
        ([2], "int32", "00000000"),
        ([], "int64", ""),
    ],
)
def test_tensor_bytes_and_dimensions_must_be_canonical_and_complete(
    shape: list[bool] | list[int] | list[float],
    dtype: str,
    data_hex: str,
) -> None:
    with pytest.raises(ValidationError):
        TensorSnapshot.model_validate(
            {"shape": shape, "dtype": dtype, "device": "cpu", "data_hex": data_hex}
        )


def test_a_saved_registration_loads_back_equal() -> None:
    input_payload: dict[str, JsonValue] = {
        "tensors": {
            "x": {
                "shape": [1],
                "dtype": "int32",
                "device": "cpu",
                "byte_order": "little",
                "data_hex": "01000000",
            }
        },
        "arguments": {"axis": 0},
        "layouts": {"x": {"strides": [1], "storage_offset": 0, "contiguous": True}},
        "state_ids": {"seed": "fixed"},
    }
    registered = AgreementInput.model_validate(
        {"input_id": "one", **input_payload, "input_digest": agreement_digest(input_payload)}
    )
    identity = ComputationIdentity.model_validate(
        {
            "computation_id": "f",
            "entry_point": "author:f",
            "provenance": "author_shipped",
            "files": [{"path": "author.py", "sha256": "source"}],
            "configuration_digest": "config",
            "source_anchors": ["author.py:1"],
        }
    )
    payload: dict[str, JsonValue] = {
        "obligation": "Equality",
        "source_domain": "One",
        "preconditions": [],
        "implementation": identity.model_dump(mode="json"),
        "reference": identity.model_dump(mode="json"),
        "arithmetic": "binary64",
        "comparison": {"mode": "exact"},
        "coverage": {
            "mode": "sampled",
            "description": "One",
            "completeness_basis": None,
            "source_anchors": [],
        },
        "inputs": [
            {
                "input": registered.model_dump(mode="json"),
                "output_shape": [1],
                "output_dtype": "int32",
            }
        ],
        "environment_digest": "env",
    }
    domain = AgreementDomain.model_validate(
        {**payload, "registration_digest": agreement_digest(payload)}
    )

    assert AgreementDomain.model_validate_json(domain.model_dump_json()) == domain


@pytest.mark.parametrize(
    "change",
    [
        "bytes",
        "arguments",
        "layout",
        "state",
        "layout_rank",
        "layout_missing",
        "structured_argument",
    ],
)
def test_input_digest_covers_values_arguments_layout_and_fixed_state(change: str) -> None:
    payload: dict[str, JsonValue] = {
        "tensors": {
            "x": {
                "shape": [1],
                "dtype": "int32",
                "device": "cpu",
                "byte_order": "little",
                "data_hex": "01000000",
            }
        },
        "arguments": {"axis": 0},
        "layouts": {"x": {"strides": [1], "storage_offset": 0, "contiguous": True}},
        "state_ids": {"seed": "fixed"},
    }
    digest = agreement_digest(payload)
    first = AgreementInput.model_validate({"input_id": "first", **payload, "input_digest": digest})
    second = AgreementInput.model_validate({"input_id": "alias", **payload, "input_digest": digest})
    assert first.input_digest == second.input_digest
    if change == "bytes":
        payload["tensors"] = {
            "x": {
                "shape": [1],
                "dtype": "int32",
                "device": "cpu",
                "byte_order": "little",
                "data_hex": "02000000",
            }
        }
    elif change == "arguments":
        payload["arguments"] = {"axis": 1}
    elif change == "layout":
        payload["layouts"] = {"x": {"strides": [2], "storage_offset": 0, "contiguous": False}}
    elif change == "state":
        payload["state_ids"] = {"seed": "other"}
    elif change == "layout_rank":
        payload["layouts"] = {"x": {"strides": [1, 1], "storage_offset": 0, "contiguous": True}}
    elif change == "layout_missing":
        payload["layouts"] = {}
    else:
        payload["arguments"] = {"axis": [0]}
    with pytest.raises(ValidationError):
        AgreementInput.model_validate({"input_id": "first", **payload, "input_digest": digest})
    if change in {"layout_rank", "layout_missing", "structured_argument"}:
        with pytest.raises(ValidationError):
            AgreementInput.model_validate(
                {"input_id": "first", **payload, "input_digest": agreement_digest(payload)}
            )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_digest_and_arguments_refuse_nonfinite_json_scalars(value: float) -> None:
    with pytest.raises(ValueError):
        agreement_digest({"arguments": {"x": value}})
    with pytest.raises(ValidationError):
        AgreementInput.model_validate(
            {
                "input_id": "one",
                "input_digest": "unusable",
                "tensors": {},
                "arguments": {"x": value},
                "layouts": {},
                "state_ids": {},
            }
        )


def test_input_identity_is_independent_of_unicode_argument_key_insertion_order() -> None:
    payload: dict[str, JsonValue] = {
        "tensors": {},
        "arguments": {"é": False, "a": "固定"},
        "layouts": {},
        "state_ids": {},
    }
    first = AgreementInput.model_validate(
        {"input_id": "first", **payload, "input_digest": agreement_digest(payload)}
    )
    reordered: dict[str, JsonValue] = {
        "state_ids": {},
        "layouts": {},
        "arguments": {"a": "固定", "é": False},
        "tensors": {},
    }
    second = AgreementInput.model_validate(
        {"input_id": "second", **reordered, "input_digest": first.input_digest}
    )
    assert second.input_digest == first.input_digest
    assert second.arguments == first.arguments


@pytest.mark.parametrize(
    "problem",
    [
        "aliased_payload",
        "duplicate_id",
        "library_implementation",
        "configuration",
        "environment",
        "comparison",
        "output_shape",
    ],
)
def test_registration_seal_and_identity_rules_refuse_mutated_or_aliased_domains(
    problem: str,
) -> None:
    input_payload: dict[str, JsonValue] = {
        "tensors": {},
        "arguments": {"x": 1},
        "layouts": {},
        "state_ids": {},
    }
    registered = AgreementInput.model_validate(
        {"input_id": "one", **input_payload, "input_digest": agreement_digest(input_payload)}
    )
    identity = ComputationIdentity.model_validate(
        {
            "computation_id": "f",
            "entry_point": "author:f",
            "provenance": "author_shipped",
            "files": [{"path": "author.py", "sha256": "source"}],
            "configuration_digest": "config",
            "source_anchors": ["author.py:1"],
        }
    )
    payload: dict[str, JsonValue] = {
        "obligation": "Equality",
        "source_domain": "One",
        "preconditions": [],
        "implementation": identity.model_dump(mode="json"),
        "reference": identity.model_dump(mode="json"),
        "arithmetic": "binary64",
        "comparison": {"mode": "exact"},
        "coverage": {
            "mode": "sampled",
            "description": "One",
            "completeness_basis": None,
            "source_anchors": [],
        },
        "inputs": [
            {
                "input": registered.model_dump(mode="json"),
                "output_shape": [1],
                "output_dtype": "float64",
            }
        ],
        "environment_digest": "env",
    }
    digest = agreement_digest(payload)
    AgreementDomain.model_validate({**payload, "registration_digest": digest})
    if problem in {"aliased_payload", "duplicate_id"}:
        second_input = registered.model_dump(mode="json")
        if problem == "aliased_payload":
            second_input["input_id"] = "alias"
        else:
            distinct_payload: dict[str, JsonValue] = {
                "tensors": {},
                "arguments": {"x": 2},
                "layouts": {},
                "state_ids": {},
            }
            second_input = {
                "input_id": "one",
                **distinct_payload,
                "input_digest": agreement_digest(distinct_payload),
            }
        payload["inputs"] = [
            {
                "input": registered.model_dump(mode="json"),
                "output_shape": [1],
                "output_dtype": "float64",
            },
            {"input": second_input, "output_shape": [1], "output_dtype": "float64"},
        ]
    elif problem == "library_implementation":
        payload["implementation"] = {
            **identity.model_dump(mode="json"),
            "provenance": "library_reference",
        }
    elif problem == "configuration":
        payload["implementation"] = {
            **identity.model_dump(mode="json"),
            "configuration_digest": "other",
        }
    elif problem == "environment":
        payload["environment_digest"] = "other"
    elif problem == "comparison":
        payload["comparison"] = {
            "mode": "absolute",
            "tolerance": 0.1,
            "source_anchor": "source:2",
            "justification": "Source error bound",
        }
    else:
        payload["inputs"] = [
            {
                "input": registered.model_dump(mode="json"),
                "output_shape": [True],
                "output_dtype": "float64",
            }
        ]
    with pytest.raises(ValidationError):
        AgreementDomain.model_validate({**payload, "registration_digest": digest})
    if problem in {"aliased_payload", "duplicate_id", "library_implementation", "output_shape"}:
        with pytest.raises(ValidationError):
            AgreementDomain.model_validate(
                {**payload, "registration_digest": agreement_digest(payload)}
            )


@pytest.mark.parametrize("basis", [None, "", " "])
def test_finite_exhaustion_requires_source_completeness_basis_and_anchors(
    basis: str | None,
) -> None:
    with pytest.raises(ValidationError):
        DomainCoverage(
            mode="finite_exhaustive",
            description="One",
            completeness_basis=basis,
            source_anchors=("domain:1",),
        )
    with pytest.raises(ValidationError):
        DomainCoverage(
            mode="finite_exhaustive",
            description="One",
            completeness_basis="Only member",
            source_anchors=(),
        )


@pytest.mark.parametrize("tolerance", [-0.1, float("inf"), float("nan")])
def test_absolute_error_policy_requires_a_finite_nonnegative_bound(tolerance: float) -> None:
    with pytest.raises(ValidationError):
        AbsoluteComparison(
            mode="absolute",
            tolerance=tolerance,
            source_anchor="source:1",
            justification="Source bound",
        )


@pytest.mark.parametrize("provenance", ["compiler_excerpt", "unknown"])
def test_reference_identity_cannot_admit_unapproved_provenance(
    provenance: Literal["compiler_excerpt", "unknown"],
) -> None:
    with pytest.raises(ValidationError):
        ComputationIdentity.model_validate(
            {
                "computation_id": "f",
                "entry_point": "author:f",
                "provenance": provenance,
                "files": [{"path": "author.py", "sha256": "source"}],
                "configuration_digest": "config",
                "source_anchors": ["author.py:1"],
            }
        )
