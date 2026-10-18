"""A declaration keeps its domain's JSON data exactly, in memory and after reload."""

from __future__ import annotations

import datetime
import math
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from pydantic import BaseModel, JsonValue, ValidationError

from aratest.claims import Declaration, Provenance

# Keys that collide with Pydantic model attributes or declaration fields, plus
# arbitrary text: a domain object must keep every one of them.
_KEYS = st.sampled_from(
    ["", "root", "model_config", "model_fields", "model_dump", "__class__", "__dict__", "kind"]
) | st.text(max_size=8)
_SCALARS = (
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=8)
)
_JSON_VALUES = st.recursive(
    _SCALARS,
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(_KEYS, inner, max_size=4),
    max_leaves=12,
)
_JSON_OBJECTS = st.dictionaries(_KEYS, _JSON_VALUES, max_size=5)
_PROVENANCE = st.none() | st.builds(
    Provenance, author=st.just("annotator"), model=st.none() | st.just("model-x")
)


class _Operands(BaseModel, frozen=True):
    """An inline typed domain, shaped like a reported relation's operands."""

    metric: str
    threshold: float
    groups: tuple[str, ...]
    options: dict[str, JsonValue]


_OPERANDS = st.builds(
    _Operands,
    metric=st.text(max_size=8),
    threshold=st.floats(allow_nan=False, allow_infinity=False),
    groups=st.lists(st.text(max_size=4), max_size=3).map(tuple),
    options=_JSON_OBJECTS,
)


@given(data=_JSON_OBJECTS, provenance=_PROVENANCE)
@example(data={}, provenance=None)
@example(data={"root": {}, "model_config": [], "__dict__": None}, provenance=None)
def test_json_domain_data_survives_a_json_reload(
    data: dict[str, Any], provenance: Provenance | None
) -> None:
    declared = Declaration(claim_id="c1", kind="consistency", domain=data, provenance=provenance)
    reloaded = Declaration.model_validate_json(declared.model_dump_json())

    assert declared.domain.model_dump(mode="json") == data
    assert reloaded == declared


@given(operands=_OPERANDS)
def test_a_typed_domain_and_its_json_data_declare_the_same_domain(operands: _Operands) -> None:
    from_model = Declaration(claim_id="c1", kind="consistency", domain=operands)
    from_data = Declaration(
        claim_id="c1", kind="consistency", domain=operands.model_dump(mode="json")
    )
    reloaded = Declaration.model_validate_json(from_model.model_dump_json())

    assert from_model == from_data == reloaded
    assert _Operands.model_validate(reloaded.domain.model_dump(mode="json")) == operands


def test_later_changes_to_the_source_mapping_do_not_reach_the_declaration() -> None:
    nested: dict[str, JsonValue] = {"axes": ["dataset"]}
    source: dict[str, JsonValue] = {"over": nested}
    declared = Declaration(claim_id="c1", kind="consistency", domain=source)

    nested["axes"] = []
    source["added"] = 1

    assert declared.domain.model_dump(mode="json") == {"over": {"axes": ["dataset"]}}


_NON_FINITE = [math.nan, math.inf, -math.inf]


def _typed(threshold: float = 0.5, options: dict[str, JsonValue] | None = None) -> _Operands:
    return _Operands(metric="m", threshold=threshold, groups=(), options=options or {})


@pytest.mark.parametrize("bad", _NON_FINITE)
@pytest.mark.parametrize(
    "domain",
    [
        lambda bad: {"value": bad},
        lambda bad: {"nested": {"deeper": [1.0, bad]}},
        lambda bad: _typed(options={"value": bad}),
        lambda bad: _typed(options={"nested": {"deeper": [1.0, bad]}}),
        lambda bad: _typed(threshold=bad),
    ],
    ids=["top-level", "nested", "typed-top-level", "typed-nested", "typed-field"],
)
def test_non_finite_domain_numbers_are_rejected_not_nulled(bad: float, domain: Any) -> None:
    with pytest.raises(ValidationError):
        Declaration(claim_id="c1", kind="consistency", domain=domain(bad))


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_numbers_in_reloaded_json_are_rejected(literal: str) -> None:
    document = f'{{"claim_id": "c1", "kind": "consistency", "domain": {{"x": {literal}}}}}'
    with pytest.raises(ValidationError):
        Declaration.model_validate_json(document)


@pytest.mark.parametrize(
    "domain",
    [
        {"value": object()},
        {"value": b"bytes"},
        {"value": {1, 2}},
        {"value": datetime.date(2026, 10, 1)},
        {1: "non-string key"},
        ["not", "an", "object"],
        "not an object",
        3,
        None,
    ],
    ids=[
        "object",
        "bytes",
        "set",
        "date",
        "int-key",
        "list-domain",
        "str-domain",
        "int-domain",
        "none-domain",
    ],
)
def test_values_json_cannot_carry_are_rejected_not_dropped(domain: object) -> None:
    with pytest.raises(ValidationError):
        Declaration(claim_id="c1", kind="consistency", domain=domain)
