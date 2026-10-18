"""Exact counts and finite declarations reject scalar and uncertain substitutes."""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, ValidationError

from aratest.catalog.reported import ReportedCountDomain, ReportedCountPredicate
from aratest.claims import Measurement, MeasurementSet, ObservedCount, SourceRef


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("numerator", True),
        ("numerator", 0.0),
        ("numerator", "0"),
        ("numerator", -1),
        ("numerator", 26),
        ("denominator", True),
        ("denominator", 25.0),
        ("denominator", "25"),
        ("denominator", 0),
        ("denominator", -1),
        ("column", True),
        ("column", 1.0),
        ("column", "1"),
        ("column", -1),
    ],
)
def test_counts_refuse_noninteger_and_out_of_range_fields(field: str, value: object) -> None:
    data: dict[str, object] = {
        "metric": "successes",
        "at": {"target": "A"},
        "numerator": 0,
        "denominator": 25,
        "column": 1,
        "source": {"kind": "table", "path": "results.md", "line": 5, "raw": "0 / 25"},
    }
    data[field] = value
    with pytest.raises(ValidationError):
        ObservedCount.model_validate(data)
    with pytest.raises(ValidationError):
        ObservedCount.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    "source",
    [
        {"kind": "table", "path": "results.md", "raw": "0 / 25"},
        {
            "kind": "table",
            "path": "results.md",
            "line": 5,
            "raw": "0 / 25",
            "qualifications": [{"kind": "approximate", "line": 1, "quote": "Approximate counts"}],
        },
    ],
)
def test_exact_counts_require_source_position_and_refuse_approximation(
    source: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ObservedCount.model_validate(
            {
                "metric": "successes",
                "at": {"target": "A"},
                "numerator": 0,
                "denominator": 25,
                "column": 1,
                "source": source,
            }
        )


@pytest.mark.parametrize("numerator", [0, 25, 10**30])
def test_count_extremes_survive_json_without_entering_scalar_selection(numerator: int) -> None:
    count = ObservedCount(
        metric="successes",
        at={"target": "A", "radius": "4/255"},
        numerator=numerator,
        denominator=max(25, numerator),
        column=0,
        source=SourceRef(
            kind="table", path="results.md", line=5, raw=f"{numerator} / {max(25, numerator)}"
        ),
    )
    scalar = Measurement(
        metric="successes",
        at={"target": "A"},
        value=0,
        precision=1,
        source=SourceRef(kind="table", path="results.md", line=6, raw="0"),
    )
    measurements = MeasurementSet(measurements=(scalar,), counts=(count,))
    restored = MeasurementSet.model_validate_json(measurements.model_dump_json())
    assert restored.select_counts("successes", {"target": "A"}) == (count,)
    assert restored.select_counts("successes", {"radius": "missing"}) == ()
    assert restored.select_counts("other", {}) == ()
    assert restored.select("successes", {"target": "A"}) == (scalar,)
    assert isinstance(restored.counts[0].numerator, int)


_MEMBER: dict[str, object] = {
    "member_id": "opaque/member: A",
    "selector": {"metric": "successes", "at": {"target": "A"}},
    "denominator": 25,
}
_PREDICATE: dict[str, object] = {"comparator": "eq", "target": 0}


@pytest.mark.parametrize(
    ("model", "data"),
    [
        *(
            pytest.param(
                ReportedCountPredicate,
                {"comparator": "eq", "target": target},
                id=f"target-{target!r}",
            )
            for target in (True, 0.0, "0", None)
        ),
        *(
            pytest.param(
                ReportedCountDomain,
                {"members": [{**_MEMBER, "denominator": denominator}], "predicate": _PREDICATE},
                id=f"denominator-{denominator!r}",
            )
            for denominator in (True, 25.0, "25", 0, -1, None)
        ),
        pytest.param(
            ReportedCountDomain,
            {
                "members": [{key: value for key, value in _MEMBER.items() if key != "denominator"}],
                "predicate": _PREDICATE,
            },
            id="missing-denominator",
        ),
        pytest.param(
            ReportedCountDomain, {"members": [], "predicate": _PREDICATE}, id="empty-population"
        ),
        pytest.param(
            ReportedCountDomain,
            {"members": [_MEMBER, _MEMBER], "predicate": _PREDICATE},
            id="duplicate-member-id",
        ),
        pytest.param(
            ReportedCountDomain,
            {"members": [_MEMBER], "predicate": _PREDICATE, "min_pass": 1},
            id="min-pass",
        ),
    ],
)
def test_an_invalid_count_declaration_is_refused(
    model: type[BaseModel], data: dict[str, object]
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(data)


def test_predicates_preserve_exact_signed_integer_targets() -> None:
    predicate = ReportedCountPredicate(comparator="eq", target=-(10**30))
    assert ReportedCountPredicate.model_validate_json(predicate.model_dump_json()) == predicate
