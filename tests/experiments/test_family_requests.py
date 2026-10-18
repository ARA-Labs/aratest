"""Request policy for the catalog experiment families.

Each test resolves a real catalog family through the installed registry and
asks `experiment_request` for a task with an inline binding. A binding for
another family or version, and parameters that would change what the
experiment is, are refused before any agent could run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from aratest.claims import FamilyBinding
from aratest.experiments import (
    ExperimentFamily,
    FamilyBindingMismatch,
    FamilyParamsInvalid,
    FamilyRegistry,
    experiment_request,
)

_ARA: Final[Path] = Path("/ara")
_OUTPUT: Final[Path] = Path("/out/report.json")

_VALID: Final[dict[str, dict[str, JsonValue]]] = {
    "seed_resampling": {
        "metric": "rejection_proportion",
        "n_seeds": 3,
        "negative_controls": [{"control_id": "labels", "change": "permute the group labels"}],
    },
    "order_permutation": {"metric": "mean_c2st", "n_orders": 2, "repetitions": 2},
    "null_calibration": {
        "metric": "rejection_proportion",
        "null": "permute the pooled group labels",
        "null_factor": "label_permutation",
        "null_level": 1,
        "positive_controls": [{"control_id": "separation", "change": "keep the labels"}],
    },
    "config_substitution": {
        "metric": "rejection_proportion",
        "factor": "temperature",
        "baseline": "released",
        "substituted": "paper",
        "n_units": 20,
        "record_samples": True,
    },
}


def _family(family_id: str) -> ExperimentFamily:
    return FamilyRegistry.default().get(family_id, "1")


def _request(family_id: str, params: dict[str, JsonValue]) -> None:
    family = _family(family_id)
    binding = FamilyBinding(family_id=family_id, version=family.version, params=params)
    experiment_request(family, binding, ara_path=_ARA, output_path=_OUTPUT)


@pytest.mark.parametrize("family_id", sorted(_VALID))
def test_the_documented_parameters_build_a_request(family_id: str) -> None:
    _request(family_id, _VALID[family_id])


@pytest.mark.parametrize("family_id", sorted(_VALID))
@pytest.mark.parametrize("change", ["family", "version"])
def test_a_binding_for_another_family_or_version_is_refused(family_id: str, change: str) -> None:
    family = _family(family_id)
    other = next(name for name in sorted(_VALID) if name != family_id)
    binding = FamilyBinding(
        family_id=other if change == "family" else family_id,
        version="2" if change == "version" else family.version,
        params=_VALID[family_id],
    )
    with pytest.raises(FamilyBindingMismatch):
        experiment_request(family, binding, ara_path=_ARA, output_path=_OUTPUT)


def _with(family_id: str, **changes: JsonValue) -> dict[str, JsonValue]:
    return {**_VALID[family_id], **changes}


def _without(family_id: str, field: str) -> dict[str, JsonValue]:
    return {name: value for name, value in _VALID[family_id].items() if name != field}


_DUPLICATE_CONTROLS: Final[list[JsonValue]] = [
    {"control_id": "c", "change": "one change"},
    {"control_id": "c", "change": "another change"},
]


@pytest.mark.parametrize(
    ("family_id", "params"),
    [
        pytest.param("seed_resampling", _without("seed_resampling", "metric"), id="no-metric"),
        pytest.param("seed_resampling", _with("seed_resampling", metric="  "), id="blank-metric"),
        pytest.param(
            "seed_resampling",
            _with("seed_resampling", seed_roles=["init", "init"]),
            id="seed-role-twice",
        ),
        pytest.param(
            "seed_resampling",
            _with("seed_resampling", negative_controls=_DUPLICATE_CONTROLS),
            id="control-twice",
        ),
        pytest.param("order_permutation", _with("order_permutation", n_orders=0), id="no-order"),
        pytest.param(
            "order_permutation", _with("order_permutation", scope="random"), id="unknown-scope"
        ),
        pytest.param(
            "null_calibration",
            _with("null_calibration", positive_controls=[]),
            id="no-positive-control",
        ),
        pytest.param(
            "null_calibration", _without("null_calibration", "null_factor"), id="no-null-factor"
        ),
        pytest.param(
            "null_calibration",
            _with("null_calibration", null_level=[1]),
            id="non-scalar-null-level",
        ),
        pytest.param(
            "null_calibration", _with("null_calibration", nuisance_levels=0), id="no-nuisance"
        ),
        pytest.param(
            "config_substitution",
            _with("config_substitution", substituted="released"),
            id="same-value",
        ),
        pytest.param(
            "config_substitution",
            _with("config_substitution", baseline=1, substituted=1.0),
            id="same-number",
        ),
        pytest.param("config_substitution", _with("config_substitution", n_units=0), id="no-unit"),
        pytest.param(
            "config_substitution",
            _with("config_substitution", controls=_DUPLICATE_CONTROLS),
            id="control-twice",
        ),
    ],
)
def test_parameters_that_change_the_experiment_are_refused(
    family_id: str, params: dict[str, JsonValue]
) -> None:
    with pytest.raises(FamilyParamsInvalid):
        _request(family_id, params)


@given(n_seeds=st.integers(min_value=-3, max_value=50), repetitions=st.integers(-3, 50))
def test_seed_counts_are_accepted_exactly_when_they_describe_a_resampling(
    n_seeds: int, repetitions: int
) -> None:
    params = _with("seed_resampling", n_seeds=n_seeds, repetitions=repetitions)
    if n_seeds >= 2 and repetitions >= 1:
        _request("seed_resampling", params)
    else:
        with pytest.raises(FamilyParamsInvalid):
            _request("seed_resampling", params)


@pytest.mark.parametrize(
    ("baseline", "substituted"),
    [(1, "1"), (True, 1), (0.5, 0.25)],
)
def test_values_of_different_kinds_or_numbers_are_a_substitution(
    baseline: JsonValue, substituted: JsonValue
) -> None:
    _request(
        "config_substitution",
        _with("config_substitution", baseline=baseline, substituted=substituted),
    )
