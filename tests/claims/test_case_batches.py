"""Coverage means what it says, and a saved case batch loses nothing on reload."""

from __future__ import annotations

import math
from typing import Any, ClassVar

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, JsonValue, ValidationError

from aratest.claims import (
    Case,
    CaseBatch,
    CaseModelMismatch,
    CaseSchemaError,
    CaseSchemaMismatch,
    Coverage,
    SavedCase,
    SavedCaseBatch,
    SchemaRef,
)


class _Trial(BaseModel, frozen=True, extra="forbid"):
    """An inline case model: one seed's scores, with nested JSON labels."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.trial", version="1")

    seed: int
    scores: tuple[float, ...]
    labels: dict[str, JsonValue]


class _OtherTrial(BaseModel, frozen=True, extra="forbid"):
    """The same fields as `_Trial`, under another schema."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.trial", version="2")

    seed: int
    scores: tuple[float, ...]
    labels: dict[str, JsonValue]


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


@st.composite
def _batches(draw: st.DrawFn) -> CaseBatch[_Trial]:
    """A batch of distinct case IDs whose values may repeat, with derived coverage."""

    ids = draw(st.lists(st.text(min_size=1, max_size=6).filter(str.strip), unique=True))
    pool = draw(st.lists(_TRIALS, min_size=1, max_size=3))
    values = [draw(st.sampled_from(pool)) for _ in ids]
    rejected = draw(st.integers(min_value=0, max_value=2))
    shortfall = draw(st.integers(min_value=0, max_value=2))
    complete = rejected == 0 and shortfall == 0
    coverage = Coverage(
        expected=len(ids) + shortfall,
        obtained=len(ids),
        rejected=rejected,
        complete=complete,
        reasons=() if complete else ("the generator ran out of seeds",),
    )
    return CaseBatch[_Trial](
        schema_ref=_Trial.case_schema,
        cases=tuple(Case[_Trial](case_id=i, value=v) for i, v in zip(ids, values, strict=True)),
        coverage=coverage,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"expected": 3, "obtained": 3, "complete": True},
        {"expected": 0, "obtained": 0, "complete": True},
        {"expected": 3, "obtained": 2, "complete": False, "reasons": ("seed 3 timed out",)},
        {"expected": 3, "obtained": 3, "rejected": 1, "complete": False, "reasons": ("bad",)},
    ],
    ids=["complete", "complete-empty", "short", "rejected"],
)
def test_admissible_coverage_is_accepted(fields: dict[str, Any]) -> None:
    Coverage.model_validate(fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"expected": 3, "obtained": 2, "complete": True},
        {"expected": 3, "obtained": 3, "rejected": 1, "complete": True},
        {"expected": 3, "obtained": 3, "complete": True, "reasons": ("why",)},
        {"expected": 3, "obtained": 2, "complete": False},
        {"expected": 2, "obtained": 3, "complete": False, "reasons": ("extra",)},
        {"expected": 2, "obtained": 3, "complete": True},
    ],
    ids=[
        "complete-but-short",
        "complete-but-rejected",
        "complete-with-reasons",
        "incomplete-without-reason",
        "obtained-above-expected",
        "complete-above-expected",
    ],
)
def test_contradictory_coverage_is_rejected(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Coverage.model_validate(fields)


_ONE = _Trial(seed=1, scores=(0.5,), labels={})
_COMPLETE_2 = Coverage(expected=2, obtained=2, complete=True)


@pytest.mark.parametrize(
    ("case_ids", "coverage"),
    [
        (("a", "a"), _COMPLETE_2),
        (("a",), _COMPLETE_2),
        (("a", "b", "c"), _COMPLETE_2),
    ],
    ids=["repeated-id", "fewer-than-obtained", "more-than-obtained"],
)
def test_a_batch_contradicting_its_coverage_is_rejected(
    case_ids: tuple[str, ...], coverage: Coverage
) -> None:
    with pytest.raises(ValidationError):
        CaseBatch[_Trial](
            schema_ref=_Trial.case_schema,
            cases=tuple(Case[_Trial](case_id=i, value=_ONE) for i in case_ids),
            coverage=coverage,
        )
    with pytest.raises(ValidationError):
        SavedCaseBatch(
            schema_ref=_Trial.case_schema,
            cases=tuple(SavedCase(case_id=i, value={"seed": 1}) for i in case_ids),
            coverage=coverage,
        )


@given(batch=_batches())
def test_saving_a_batch_loses_nothing(batch: CaseBatch[_Trial]) -> None:
    saved = batch.saved()
    reloaded = SavedCaseBatch.model_validate_json(saved.model_dump_json())

    assert saved.typed(_Trial) == batch
    assert reloaded == saved
    assert reloaded.typed(_Trial) == batch
    assert [c.case_id for c in reloaded.typed(_Trial).cases] == [c.case_id for c in batch.cases]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_a_non_finite_case_value_is_refused_not_nulled(bad: float) -> None:
    batch = CaseBatch[_Trial](
        schema_ref=_Trial.case_schema,
        cases=(Case[_Trial](case_id="a", value=_Trial(seed=1, scores=(bad,), labels={})),),
        coverage=Coverage(expected=1, obtained=1, complete=True),
    )
    with pytest.raises(ValueError):
        batch.saved()
    with pytest.raises(ValidationError):
        SavedCase(case_id="a", value={"scores": [bad]})


def test_loading_as_another_schema_fails_before_reading_payloads() -> None:
    # The payload is not a valid `_OtherTrial`, so only the schema check can
    # raise `CaseSchemaMismatch`.
    saved = SavedCaseBatch(
        schema_ref=_Trial.case_schema,
        cases=(SavedCase(case_id="a", value={"unrelated": True}),),
        coverage=Coverage(expected=1, obtained=1, complete=True),
    )
    with pytest.raises(CaseSchemaMismatch):
        saved.typed(_OtherTrial)
    with pytest.raises(CaseSchemaError):
        saved.typed(_Unnamed)


@given(trials=st.lists(_TRIALS, max_size=4))
def test_a_batch_built_from_an_iterable_numbers_its_cases_in_order(
    trials: list[_Trial],
) -> None:
    batch = CaseBatch.of(_Trial, iter(trials))

    assert [case.case_id for case in batch.cases] == [f"case-{i}" for i in range(len(trials))]
    assert [case.value for case in batch.cases] == trials
    assert batch.coverage == Coverage(expected=len(trials), obtained=len(trials), complete=True)
    assert batch.saved().typed(_Trial) == batch


@given(trials=st.dictionaries(st.text(min_size=1, max_size=6).filter(str.strip), _TRIALS))
def test_a_batch_built_from_a_mapping_keeps_its_keys_and_order(trials: dict[str, _Trial]) -> None:
    batch = CaseBatch.of(_Trial, trials)

    assert [(case.case_id, case.value) for case in batch.cases] == list(trials.items())


class _SubTrial(_Trial, frozen=True):
    """A subclass of `_Trial`, which is not exactly the case model."""


@pytest.mark.parametrize(
    "bad",
    [_OtherTrial(seed=1, scores=(), labels={}), _SubTrial(seed=1, scores=(), labels={})],
)
@pytest.mark.parametrize("as_mapping", [True, False])
def test_a_value_of_another_model_is_refused_naming_its_case(
    bad: BaseModel, as_mapping: bool
) -> None:
    values: Any = {"a": _ONE, "b": bad} if as_mapping else [_ONE, bad]

    with pytest.raises(CaseModelMismatch) as raised:
        CaseBatch.of(_Trial, values)

    assert raised.value.case_id == ("b" if as_mapping else "case-1")
