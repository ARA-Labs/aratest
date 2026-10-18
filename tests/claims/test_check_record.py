"""A saved binding restores its typed binding, and a check record cannot contradict itself."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, JsonValue, ValidationError

from aratest.claims import (
    Binding,
    BoundInputs,
    Case,
    CaseBatch,
    CheckRecord,
    Coverage,
    Declaration,
    Measurement,
    PropertyCheck,
    RelationIdentity,
    SavedBinding,
    SchemaRef,
    SourceRef,
    Spread,
    StatusPolicy,
    Violated,
    Witness,
)


class _Operands(BaseModel, frozen=True, extra="forbid"):
    """An inline domain model with a nested field and a default."""

    metric: str
    threshold: float
    options: dict[str, JsonValue] = {"tail": "upper"}


class _Run(BaseModel, frozen=True, extra="forbid"):
    """An inline case model: one run's metric values."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.run", version="1")

    values: tuple[float, ...]


_FINITE = st.floats(allow_nan=False, allow_infinity=False)
_TEXT = st.text(min_size=1, max_size=6).filter(str.strip)
_JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | _FINITE | st.text(max_size=6),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=4), inner),
    max_leaves=8,
)
_OPERANDS = st.builds(
    _Operands,
    metric=_TEXT,
    threshold=_FINITE,
    options=st.dictionaries(st.text(max_size=4), _JSON, max_size=3),
)
_MEASUREMENTS = st.builds(
    Measurement,
    metric=_TEXT,
    at=st.dictionaries(_TEXT, _TEXT, max_size=2),
    value=_FINITE,
    precision=st.floats(min_value=0, allow_infinity=False),
    approximate=st.booleans(),
    spread=st.none()
    | st.builds(
        Spread,
        kind=st.sampled_from(["plus_minus", "std", "stderr"]),
        value=st.floats(min_value=0, allow_infinity=False),
    ),
    source=st.builds(
        SourceRef,
        kind=st.sampled_from(["table", "figure", "text", "run"]),
        path=_TEXT,
        line=st.none() | st.integers(min_value=1),
        raw=st.text(max_size=6),
    ),
)


@given(operands=_OPERANDS, measurements=st.lists(_MEASUREMENTS, max_size=3))
def test_a_saved_binding_restores_the_typed_binding(
    operands: _Operands, measurements: list[Measurement]
) -> None:
    binding = Binding[_Operands, _Run](
        claim_id="C1",
        revision="r1",
        domain=operands,
        claim_statement="accuracy exceeds 0.85",
        claim_conditions="on held-out data",
        measurements=tuple(measurements),
    )
    saved = SavedBinding.of(binding)

    assert Binding[_Operands, _Run].model_validate_json(saved.model_dump_json()) == binding


def test_a_non_finite_domain_cannot_be_saved() -> None:
    binding = Binding[_Operands, _Run](
        claim_id="C1", revision="r1", domain=_Operands(metric="m", threshold=float("nan"))
    )
    with pytest.raises(ValueError):
        SavedBinding.of(binding)


def _valid_check() -> dict[str, Any]:
    """A consistent property check's JSON data, for the contradiction cases to edit."""

    operands = _Operands(metric="accuracy", threshold=0.85)
    batch = CaseBatch[_Run](
        schema_ref=_Run.case_schema,
        cases=(Case[_Run](case_id="seed-1", value=_Run(values=(0.84,))),),
        coverage=Coverage(expected=1, obtained=1, complete=True),
    )
    check = PropertyCheck(
        inputs=BoundInputs(
            declaration=Declaration(claim_id="C1", kind="threshold", domain=operands),
            relation=RelationIdentity(kind="threshold", version="1"),
            binding=SavedBinding.of(
                Binding[_Operands, _Run](claim_id="C1", revision="r1", domain=operands)
            ),
            case_schema=_Run.case_schema,
        ),
        batch=batch.saved(),
        policy=StatusPolicy.DEFAULT,
        outcome=Violated(witnesses=(Witness(case_id="seed-1", detail="0.84 < 0.85"),)),
    )
    return check.model_dump(mode="json")


def _witness_outside_batch(data: dict[str, Any]) -> None:
    data["outcome"]["witnesses"] = [{"case_id": "seed-9", "detail": ""}]


def _other_case_schema(data: dict[str, Any]) -> None:
    data["inputs"]["case_schema"] = {"id": "tests.run", "version": "2"}


def _other_declared_kind(data: dict[str, Any]) -> None:
    data["inputs"]["declaration"]["kind"] = "consistency"


def _binding_for_other_claim(data: dict[str, Any]) -> None:
    data["inputs"]["binding"]["claim_id"] = "C2"


@pytest.mark.parametrize(
    "contradict",
    [_witness_outside_batch, _other_case_schema, _other_declared_kind, _binding_for_other_claim],
)
def test_a_property_check_cannot_contradict_itself(
    contradict: Callable[[dict[str, Any]], None],
) -> None:
    data = _valid_check()
    PropertyCheck.model_validate(data)
    contradict(data)

    with pytest.raises(ValidationError):
        PropertyCheck.model_validate(data)


@pytest.mark.parametrize(
    "record",
    [
        {"format_version": 1, "checks": []},
        {"format_version": 2, "checks": [_valid_check()]},
    ],
    ids=["no-checks", "unknown-format"],
)
def test_a_record_needs_a_check_and_a_known_format(record: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CheckRecord.model_validate(record)
