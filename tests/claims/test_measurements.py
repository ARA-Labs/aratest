"""`MeasurementSet.select` returns exactly the matching measurements, in set order."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from aratest.claims import Measurement, MeasurementSet, SourceRef

# Small alphabets so generated queries often match.
_METRICS = st.sampled_from(["accuracy", "bleu", "loss"])
_AXES = st.sampled_from(["dataset", "model", "seed"])
_VALUES = st.sampled_from(["a", "b", "c"])
_COORDINATES = st.dictionaries(_AXES, _VALUES, max_size=3)
_MEASUREMENTS = st.builds(
    Measurement,
    metric=_METRICS,
    at=_COORDINATES,
    value=st.floats(allow_nan=False, allow_infinity=False),
    precision=st.sampled_from([0.0, 0.01, 0.1]),
    approximate=st.booleans(),
    source=st.builds(
        SourceRef,
        kind=st.sampled_from(["table", "figure", "text", "run"]),
        path=st.just("evidence/tables/table1.md"),
        raw=st.text(max_size=6),
    ),
)


def _matches(measurement: Measurement, metric: str, where: dict[str, str]) -> bool:
    """The test's own statement of a match: the metric and every queried coordinate."""

    return measurement.metric == metric and all(
        measurement.at.get(axis) == value for axis, value in where.items()
    )


@given(
    measurements=st.lists(_MEASUREMENTS, max_size=12),
    metric=_METRICS,
    where=_COORDINATES,
)
def test_select_returns_exactly_the_matching_measurements_in_set_order(
    measurements: list[Measurement], metric: str, where: dict[str, str]
) -> None:
    measurement_set = MeasurementSet(measurements=tuple(measurements))

    selected = measurement_set.select(metric, where)

    assert all(_matches(measurement, metric, where) for measurement in selected)
    assert selected == tuple(m for m in measurement_set.measurements if _matches(m, metric, where))


@pytest.mark.parametrize("flags", [{}, {"approximate": False}])
def test_source_qualified_approximation_cannot_be_treated_as_precise(
    flags: dict[str, bool],
) -> None:
    with pytest.raises(ValidationError):
        Measurement.model_validate(
            {
                "metric": "accuracy",
                "at": {"method": "A"},
                "value": 20.6,
                "precision": 0.1,
                **flags,
                "source": {
                    "kind": "table",
                    "path": "evidence/tables/results.md",
                    "line": 4,
                    "raw": "20.6",
                    "qualifications": [
                        {"kind": "approximate", "line": 2, "quote": "Approximate accuracy"}
                    ],
                },
            }
        )
