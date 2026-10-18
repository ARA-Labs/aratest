"""`case_batches` draws valid, complete batches that survive saving with every value and ID."""

from __future__ import annotations

from typing import ClassVar

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, JsonValue

from aratest.claims import (
    CaseBatch,
    CaseModelMismatch,
    CaseSchemaError,
    CaseSchemaMismatch,
    Coverage,
    SchemaRef,
)
from aratest.generators import case_batches


class _Trial(BaseModel, frozen=True, extra="forbid"):
    """An inline case model: one seed's scores, with nested JSON labels."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.trial", version="1")

    seed: int
    scores: tuple[float, ...]
    labels: dict[str, JsonValue]


class _TaggedTrial(_Trial, frozen=True):
    """A subclass of the case model with a field `_Trial` would drop on save."""

    tag: str = "extra"


class _Unnamed(BaseModel, frozen=True):
    """A case model that declares no schema."""

    seed: int


_FINITE = st.floats(allow_nan=False, allow_infinity=False)
_JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | _FINITE | st.text(max_size=6),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=4), inner),
    max_leaves=8,
)
_TRIALS = st.builds(
    _Trial,
    seed=st.integers(),
    scores=st.lists(_FINITE, max_size=4).map(tuple),
    labels=st.dictionaries(st.text(max_size=4), _JSON, max_size=3),
)


def _complete(size: int) -> Coverage:
    return Coverage(expected=size, obtained=size, complete=True)


@given(
    data=st.data(),
    min_size=st.integers(min_value=0, max_value=4),
    extra=st.integers(min_value=0, max_value=4),
    restated=st.none() | st.just(_Trial.case_schema),
)
def test_a_drawn_batch_has_the_models_schema_complete_coverage_and_its_size_bounds(
    data: st.DataObject, min_size: int, extra: int, restated: SchemaRef | None
) -> None:
    batch = data.draw(
        case_batches(
            _TRIALS,
            case_model=_Trial,
            schema_ref=restated,
            min_size=min_size,
            max_size=min_size + extra,
        )
    )

    assert batch.schema_ref == _Trial.case_schema
    assert batch.coverage == _complete(len(batch.cases))
    assert min_size <= len(batch.cases) <= min_size + extra


@given(
    value=_TRIALS,
    data=st.data(),
)
def test_equal_values_stay_independent_cases(value: _Trial, data: st.DataObject) -> None:
    batch = data.draw(case_batches(st.just(value), case_model=_Trial, min_size=2, max_size=5))
    reloaded = batch.saved().typed(_Trial)

    assert [case.value for case in reloaded.cases] == [value] * len(batch.cases)
    assert len({case.case_id for case in reloaded.cases}) == len(batch.cases) >= 2


def test_a_schema_ref_cannot_override_the_case_models_schema() -> None:
    with pytest.raises(CaseSchemaMismatch):
        case_batches(
            _TRIALS, case_model=_Trial, schema_ref=SchemaRef(id="tests.trial", version="2")
        )
    with pytest.raises(CaseSchemaError):
        case_batches(st.builds(_Unnamed, seed=st.integers()), case_model=_Unnamed)


def test_a_drawn_subclass_value_is_refused_rather_than_coerced() -> None:
    tagged = st.builds(_TaggedTrial, seed=st.integers(), scores=st.just(()), labels=st.just({}))

    @given(batch=case_batches(tagged, case_model=_Trial, min_size=1))
    def draw(batch: CaseBatch[_Trial]) -> None:
        raise AssertionError(f"a batch of a subclass's values was drawn: {batch!r}")

    with pytest.raises(CaseModelMismatch):
        draw()
