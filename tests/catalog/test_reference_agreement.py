"""Registered reference comparisons preserve coverage and completed counterexamples."""

from __future__ import annotations

import hashlib
import json
import struct
from typing import Literal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from aratest.catalog.agreement import (
    REFERENCE_AGREEMENT,
    AgreementCase,
    AgreementDomain,
    AgreementInput,
    ComputationIdentity,
    SourceIdentity,
    TensorSnapshot,
    agreement_digest,
)
from aratest.claims import Binding, Case, Inconclusive, Violated, check_relation_laws

type CoverageMode = Literal["sampled", "finite_exhaustive"]

_IMPLEMENTATION = ComputationIdentity(
    computation_id="candidate",
    entry_point="author:f",
    provenance="author_shipped",
    files=(
        SourceIdentity(
            path="author.py", sha256=hashlib.sha256(b"def f(x): return x\n").hexdigest()
        ),
    ),
    configuration_digest="fixed-config",
    source_anchors=("author.py:1",),
)
_REFERENCE = ComputationIdentity(
    computation_id="reference",
    entry_point="library:f",
    provenance="library_reference",
    files=(SourceIdentity(path="library.py", sha256="frozen-library"),),
    configuration_digest="fixed-reference",
    source_anchors=("library.py:1",),
)


def _input(index: int) -> AgreementInput:
    payload: dict[str, JsonValue] = {
        "tensors": {
            "x": {
                "shape": [1],
                "dtype": "float64",
                "device": "cpu",
                "byte_order": "little",
                "data_hex": struct.pack("<d", float(index)).hex(),
            }
        },
        "arguments": {"axis": index},
        "layouts": {"x": {"strides": [1], "storage_offset": 0, "contiguous": True}},
        "state_ids": {"rng": "frozen-state"},
    }
    return AgreementInput.model_validate(
        {"input_id": f"input-{index}", **payload, "input_digest": agreement_digest(payload)}
    )


_INPUTS = (_input(0), _input(1))


def _domain(coverage: CoverageMode) -> AgreementDomain:
    """Two registered inputs, compared exactly, under `coverage`."""

    payload: dict[str, JsonValue] = {
        "obligation": "The completed function agrees on registered inputs.",
        "source_domain": "Two explicitly enumerated values.",
        "preconditions": ["Finite inputs and outputs."],
        "implementation": _IMPLEMENTATION.model_dump(mode="json"),
        "reference": _REFERENCE.model_dump(mode="json"),
        "arithmetic": "IEEE binary64, no overflow",
        "comparison": {"mode": "exact"},
        "coverage": {
            "mode": coverage,
            "description": "Two inputs",
            "completeness_basis": "Both source members enumerated"
            if coverage == "finite_exhaustive"
            else None,
            "source_anchors": ["domain.md:1"],
        },
        "inputs": [
            {"input": value.model_dump(mode="json"), "output_shape": [1], "output_dtype": "float64"}
            for value in _INPUTS
        ],
        "environment_digest": "frozen-env",
    }
    return AgreementDomain.model_validate(
        {**payload, "registration_digest": agreement_digest(payload)}
    )


def _binding(domain: AgreementDomain) -> Binding[AgreementDomain, AgreementCase]:
    return Binding[AgreementDomain, AgreementCase](claim_id="C", revision="r", domain=domain)


def _output(value: float) -> TensorSnapshot:
    return TensorSnapshot(
        shape=(1,), dtype="float64", device="cpu", data_hex=struct.pack("<d", value).hex()
    )


def _case(
    domain: AgreementDomain, input_index: int, candidate: float, reference: float
) -> AgreementCase:
    """A completed run of registered input `input_index` with the two outputs."""

    return AgreementCase(
        registration_digest=domain.registration_digest,
        input=_INPUTS[input_index],
        implementation=_IMPLEMENTATION,
        reference=_REFERENCE,
        candidate_output=_output(candidate),
        reference_output=_output(reference),
        environment_digest="frozen-env",
    )


@pytest.mark.parametrize(
    ("coverage", "observations", "expected"),
    [
        ("sampled", ((0, 1.0, 1.0), (1, 2.0, 2.0)), "inconclusive"),
        ("finite_exhaustive", ((0, 1.0, 1.0),), "inconclusive"),
        ("finite_exhaustive", ((0, 1.0, 1.0), (1, 2.0, 2.0)), "holds"),
        ("finite_exhaustive", ((0, 1.0, 1.0), (0, 1.0, 1.0)), "inconclusive"),
        ("finite_exhaustive", ((0, 1.0, 1.0), (0, 1.0, 1.0), (1, 2.0, 2.0)), "holds"),
        ("finite_exhaustive", ((0, 1.0, 1.0), (0, 2.0, 2.0), (1, 2.0, 2.0)), "inconclusive"),
        ("finite_exhaustive", ((0, 1.0, 1.0), (0, 3.0, 1.0)), "violated"),
        ("sampled", ((0, 3.0, 1.0),), "violated"),
    ],
)
def test_distinct_registered_coverage_and_conflicts_cannot_erase_a_counterexample(
    coverage: CoverageMode,
    observations: tuple[tuple[int, float, float], ...],
    expected: str,
) -> None:
    domain = _domain(coverage)
    binding = _binding(domain)
    states = [
        REFERENCE_AGREEMENT.observe(
            binding, Case[AgreementCase](case_id=f"observed-{index}", value=_case(domain, *row))
        )
        for index, row in enumerate(observations)
    ]

    decided = REFERENCE_AGREEMENT.fold(domain, states)

    assert decided.outcome.tag == expected
    if isinstance(decided.outcome, Violated):
        (witness,) = decided.outcome.witnesses
        trace = json.loads(witness.detail)
        assert trace["input"] == _INPUTS[0].model_dump(mode="json")
        assert trace["input_digest"] == _INPUTS[0].input_digest
        assert trace["candidate_output"]["data_hex"] == struct.pack("<d", 3.0).hex()
        assert trace["reference_output"]["data_hex"] == struct.pack("<d", 1.0).hex()
        assert trace["implementation"] == _IMPLEMENTATION.model_dump(mode="json")
        assert trace["reference"] == _REFERENCE.model_dump(mode="json")
        assert trace["failed_condition"] == "value"
        assert trace["first_differing_coordinate"] == [0]
        assert trace["candidate_value"] == 3.0
        assert trace["reference_value"] == 1.0
        assert trace["comparison"] == {"mode": "exact"}
        assert trace["arithmetic"] == domain.arithmetic
        assert trace["coverage"] == domain.coverage.model_dump(mode="json")
    if coverage == "sampled" and isinstance(decided.outcome, Inconclusive):
        assert json.loads(decided.note)["observed_inputs"] == ["input-0", "input-1"]


_VALUE = st.sampled_from([1.0, 2.0, 3.0])


@st.composite
def _cases(draw: st.DrawFn, domain: AgreementDomain) -> AgreementCase:
    """A completed run of either registered input, agreeing with the reference or not."""

    return _case(domain, draw(st.sampled_from([0, 1])), draw(_VALUE), draw(_VALUE))


@pytest.mark.parametrize("coverage", ["sampled", "finite_exhaustive"])
def test_reference_agreement_satisfies_the_monoid_laws(coverage: CoverageMode) -> None:
    domain = _domain(coverage)

    check_relation_laws(REFERENCE_AGREEMENT, _cases(domain), binding=_binding(domain))


@given(rows=st.lists(st.tuples(st.sampled_from([0, 1]), _VALUE, _VALUE), min_size=1, max_size=4))
def test_observing_a_case_again_changes_nothing(rows: list[tuple[int, float, float]]) -> None:
    domain = _domain("finite_exhaustive")
    binding = _binding(domain)
    states = [
        REFERENCE_AGREEMENT.observe(
            binding, Case[AgreementCase](case_id=f"observed-{index}", value=_case(domain, *row))
        )
        for index, row in enumerate(rows)
    ]

    assert all(REFERENCE_AGREEMENT.combine(s, s) == s for s in states)
    assert REFERENCE_AGREEMENT.fold(domain, [*states, *states]) == REFERENCE_AGREEMENT.fold(
        domain, states
    )


@pytest.mark.parametrize(
    ("dtype", "shape", "candidate_hex", "reference_hex", "expected", "condition"),
    [
        (
            "float64",
            (1,),
            struct.pack("<d", -0.0).hex(),
            struct.pack("<d", 0.0).hex(),
            "holds",
            None,
        ),
        (
            "float64",
            (1,),
            struct.pack("<d", float("nan")).hex(),
            struct.pack("<d", 1.0).hex(),
            "violated",
            "value",
        ),
        (
            "float64",
            (1,),
            struct.pack("<d", float("inf")).hex(),
            struct.pack("<d", 1.0).hex(),
            "violated",
            "value",
        ),
        (
            "int64",
            (1,),
            struct.pack("<q", 2**60 + 1).hex(),
            struct.pack("<q", 2**60).hex(),
            "violated",
            "value",
        ),
        ("bool", (1,), "01", "00", "violated", "value"),
        (
            "float64",
            (2,),
            struct.pack("<2d", 1.0, 2.0).hex(),
            struct.pack("<d", 1.0).hex(),
            "violated",
            "shape",
        ),
        (
            "float32",
            (1,),
            struct.pack("<f", 1.0).hex(),
            struct.pack("<d", 1.0).hex(),
            "violated",
            "dtype",
        ),
        (
            "float64",
            (2, 2),
            struct.pack("<4d", 0.0, 1.0, 2.0, 4.0).hex(),
            struct.pack("<4d", 0.0, 1.0, 2.0, 3.0).hex(),
            "violated",
            "value",
        ),
        ("int32", (), "01000000", "01000000", "holds", None),
        ("int32", (0,), "", "", "holds", None),
        ("int32", (2, 0, 3), "", "", "holds", None),
    ],
)
def test_exact_saved_values_shape_and_dtype_define_the_comparison(
    dtype: Literal["bool", "int32", "int64", "float32", "float64"],
    shape: tuple[int, ...],
    candidate_hex: str,
    reference_hex: str,
    expected: str,
    condition: str | None,
) -> None:
    input_payload: dict[str, JsonValue] = {
        "tensors": {},
        "arguments": {"x": 1},
        "layouts": {},
        "state_ids": {},
    }
    registered = AgreementInput.model_validate(
        {"input_id": "scalar", **input_payload, "input_digest": agreement_digest(input_payload)}
    )
    identity = ComputationIdentity(
        computation_id="f",
        entry_point="author:f",
        provenance="author_shipped",
        files=(SourceIdentity(path="author.py", sha256="source"),),
        configuration_digest="config",
        source_anchors=("author.py:1",),
    )
    reference_dtype = "float64" if condition in {"shape", "dtype"} else dtype
    reference_shape = [1] if condition in {"shape", "dtype"} else list(shape)
    payload: dict[str, JsonValue] = {
        "obligation": "Output equality",
        "source_domain": "One scalar",
        "preconditions": [],
        "implementation": identity.model_dump(mode="json"),
        "reference": identity.model_dump(mode="json"),
        "arithmetic": "Saved representable values",
        "comparison": {"mode": "exact"},
        "coverage": {
            "mode": "finite_exhaustive",
            "description": "One",
            "completeness_basis": "Only source member",
            "source_anchors": ["domain:1"],
        },
        "inputs": [
            {
                "input": registered.model_dump(mode="json"),
                "output_shape": reference_shape,
                "output_dtype": reference_dtype,
            }
        ],
        "environment_digest": "env",
    }
    domain = AgreementDomain.model_validate(
        {**payload, "registration_digest": agreement_digest(payload)}
    )
    case = AgreementCase.model_validate(
        {
            "registration_digest": domain.registration_digest,
            "input": registered,
            "implementation": identity,
            "reference": identity,
            "environment_digest": "env",
            "candidate_output": {
                "shape": shape,
                "dtype": dtype,
                "device": "cpu",
                "data_hex": candidate_hex,
            },
            "reference_output": {
                "shape": reference_shape,
                "dtype": reference_dtype,
                "device": "cpu",
                "data_hex": reference_hex,
            },
        }
    )
    state = REFERENCE_AGREEMENT.observe(
        Binding[AgreementDomain, AgreementCase](claim_id="C", revision="r", domain=domain),
        Case[AgreementCase](case_id="completed", value=case),
    )
    decided = REFERENCE_AGREEMENT.decide(domain, state)
    assert decided.outcome.tag == expected
    if isinstance(decided.outcome, Violated):
        trace = json.loads(decided.outcome.witnesses[0].detail)
        assert trace["failed_condition"] == condition
        assert trace["candidate_output"] == case.candidate_output.model_dump(mode="json")
        assert trace["reference_output"] == case.reference_output.model_dump(mode="json")
        if condition == "value":
            assert trace["first_differing_coordinate"] == ([1, 1] if shape == (2, 2) else [0])


@pytest.mark.parametrize(
    ("candidate", "reference", "tolerance", "expected"),
    [
        (1.125, 1.0, 0.125, "holds"),
        (1.125, 1.0, 0.12499999999999999, "violated"),
        (1.0000000000000002, 1.0, 0.0, "violated"),
        (0.3, 0.2, 0.09999999999999998, "holds"),
        (1e308, -1e308, 1e308, "violated"),
    ],
)
def test_source_tolerance_compares_representable_values_without_rounding_margin(
    candidate: float,
    reference: float,
    tolerance: float,
    expected: str,
) -> None:
    input_payload: dict[str, JsonValue] = {
        "tensors": {},
        "arguments": {"x": 1},
        "layouts": {},
        "state_ids": {},
    }
    registered = AgreementInput.model_validate(
        {"input_id": "scalar", **input_payload, "input_digest": agreement_digest(input_payload)}
    )
    identity = ComputationIdentity(
        computation_id="f",
        entry_point="author:f",
        provenance="author_shipped",
        files=(SourceIdentity(path="author.py", sha256="source"),),
        configuration_digest="config",
        source_anchors=("author.py:1",),
    )
    payload: dict[str, JsonValue] = {
        "obligation": "Source absolute bound",
        "source_domain": "One scalar",
        "preconditions": [],
        "implementation": identity.model_dump(mode="json"),
        "reference": identity.model_dump(mode="json"),
        "arithmetic": "IEEE binary64",
        "comparison": {
            "mode": "absolute",
            "tolerance": tolerance,
            "source_anchor": "source.md:3",
            "justification": "The source specifies this absolute error bound.",
        },
        "coverage": {
            "mode": "finite_exhaustive",
            "description": "One",
            "completeness_basis": "Only source member",
            "source_anchors": ["domain:1"],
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
    domain = AgreementDomain.model_validate(
        {**payload, "registration_digest": agreement_digest(payload)}
    )
    case = AgreementCase(
        registration_digest=domain.registration_digest,
        input=registered,
        implementation=identity,
        reference=identity,
        environment_digest="env",
        candidate_output=TensorSnapshot(
            shape=(1,), dtype="float64", device="cpu", data_hex=struct.pack("<d", candidate).hex()
        ),
        reference_output=TensorSnapshot(
            shape=(1,), dtype="float64", device="cpu", data_hex=struct.pack("<d", reference).hex()
        ),
    )
    state = REFERENCE_AGREEMENT.observe(
        Binding[AgreementDomain, AgreementCase](claim_id="C", revision="r", domain=domain),
        Case[AgreementCase](case_id="completed", value=case),
    )
    assert REFERENCE_AGREEMENT.decide(domain, state).outcome.tag == expected


@pytest.mark.parametrize(
    "change",
    [
        "registration",
        "environment",
        "configuration",
        "source",
        "arguments",
        "layout",
        "input_alias",
        "nonfinite_reference",
        "reference_shape",
        "reference_dtype",
    ],
)
def test_observation_refuses_changed_execution_identity_or_unusable_reference(change: str) -> None:
    input_payload: dict[str, JsonValue] = {
        "tensors": {
            "x": {
                "shape": [1],
                "dtype": "float64",
                "device": "cpu",
                "byte_order": "little",
                "data_hex": struct.pack("<d", 1.0).hex(),
            }
        },
        "arguments": {"axis": 0},
        "layouts": {"x": {"strides": [1], "storage_offset": 0, "contiguous": True}},
        "state_ids": {},
    }
    registered = AgreementInput.model_validate(
        {"input_id": "one", **input_payload, "input_digest": agreement_digest(input_payload)}
    )
    identity = ComputationIdentity(
        computation_id="f",
        entry_point="author:f",
        provenance="author_shipped",
        files=(SourceIdentity(path="author.py", sha256="source"),),
        configuration_digest="config",
        source_anchors=("author.py:1",),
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
    domain = AgreementDomain.model_validate(
        {**payload, "registration_digest": agreement_digest(payload)}
    )
    output = TensorSnapshot(
        shape=(1,), dtype="float64", device="cpu", data_hex=struct.pack("<d", 1.0).hex()
    )
    case_payload = {
        "registration_digest": domain.registration_digest,
        "input": registered.model_dump(mode="json"),
        "implementation": identity.model_dump(mode="json"),
        "reference": identity.model_dump(mode="json"),
        "environment_digest": "env",
        "candidate_output": output.model_dump(mode="json"),
        "reference_output": output.model_dump(mode="json"),
    }
    if change == "registration":
        case_payload["registration_digest"] = "other"
    elif change == "environment":
        case_payload["environment_digest"] = "other"
    elif change in {"configuration", "source"}:
        changed_identity = identity.model_dump(mode="json")
        changed_identity["configuration_digest" if change == "configuration" else "files"] = (
            "other" if change == "configuration" else [{"path": "author.py", "sha256": "changed"}]
        )
        case_payload["implementation"] = changed_identity
    elif change in {"arguments", "layout"}:
        changed_input = registered.model_dump(mode="json", exclude={"input_id", "input_digest"})
        changed_input["arguments" if change == "arguments" else "layouts"] = (
            {"axis": 1}
            if change == "arguments"
            else {"x": {"strides": [2], "storage_offset": 0, "contiguous": False}}
        )
        case_payload["input"] = {
            "input_id": "one",
            **changed_input,
            "input_digest": agreement_digest(changed_input),
        }
    elif change == "input_alias":
        case_payload["input"] = {**registered.model_dump(mode="json"), "input_id": "alias"}
    else:
        case_payload["reference_output"] = {
            "shape": [2] if change == "reference_shape" else [1],
            "dtype": "float32" if change == "reference_dtype" else "float64",
            "device": "cpu",
            "data_hex": struct.pack("<2d", 1.0, 1.0).hex()
            if change == "reference_shape"
            else struct.pack("<f", 1.0).hex()
            if change == "reference_dtype"
            else struct.pack("<d", float("nan")).hex(),
        }
    case = AgreementCase.model_validate(case_payload)
    with pytest.raises(ValueError):
        REFERENCE_AGREEMENT.observe(
            Binding[AgreementDomain, AgreementCase](claim_id="C", revision="r", domain=domain),
            Case[AgreementCase](case_id="refused", value=case),
        )
