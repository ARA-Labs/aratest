"""`differential`: substituting one value moves the metric, on average over pairs, by a least effect.

The mean paired difference is exact; meeting the least effect exactly holds.
A case that substitutes another factor or other levels is rejected.
"""

from __future__ import annotations

import statistics
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from aratest.ara import AraArtifact
from aratest.catalog.cases import Run, RunPair, SettingValue, UnitPair
from aratest.catalog.generative import DIFFERENTIAL, DifferentialDomain
from aratest.claims import (
    Binding,
    Case,
    Decided,
    Holds,
    Inconclusive,
    Violated,
    check_relation_laws,
)

_CLAIMS = """# Claims

## C01: claim C01
- **Statement**: Adam reaches a higher accuracy than SGD.
- **Status**: supported
- **Falsification criteria**: Adam is not better by at least an eighth.
- **Proof**: [E01]
- **Tags**: generative
"""


def _bound(domain: DifferentialDomain) -> Binding[DifferentialDomain, RunPair]:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "logic").mkdir()
        (root / "logic" / "claims.md").write_text(_CLAIMS, encoding="utf-8")
        return DIFFERENTIAL.bind("C01", domain, AraArtifact.load(root))


def _batch(
    pairs: list[tuple[float | None, float | None]],
    *,
    factor: str = "optimizer",
    levels: tuple[SettingValue, SettingValue] = ("sgd", "adam"),
) -> RunPair:
    def run(run_id: str, unit: int, level: SettingValue, value: float | None) -> Run:
        fields: dict[str, Any] = {"run_id": run_id, "unit": unit, "setting": {factor: level}}
        return Run(error="diverged", **fields) if value is None else Run(value=value, **fields)

    return RunPair(
        metric="accuracy",
        factor=factor,
        baseline_value=levels[0],
        substituted_value=levels[1],
        pairs=tuple(
            UnitPair(
                unit=unit,
                baseline=run(f"base-{unit}", unit, levels[0], baseline),
                substituted=run(f"sub-{unit}", unit, levels[1], substituted),
            )
            for unit, (baseline, substituted) in enumerate(pairs)
        ),
    )


def _domain(**fields: Any) -> DifferentialDomain:
    return DifferentialDomain.model_validate(
        {
            "metric": "accuracy",
            "factor": "optimizer",
            "baseline_value": "sgd",
            "substituted_value": "adam",
            "direction": "increase",
            "min_effect": 0.125,
            **fields,
        }
    )


def _decide(domain: DifferentialDomain, batches: list[RunPair]) -> Decided:
    binding = _bound(domain)
    return DIFFERENTIAL.fold(
        domain,
        [
            DIFFERENTIAL.observe(binding, Case[RunPair](case_id=f"case-{index}", value=batch))
            for index, batch in enumerate(batches)
        ],
    )


_DECISIONS: list[tuple[str, DifferentialDomain, list[RunPair], type, float]] = [
    (
        "a large enough rise",
        _domain(),
        [_batch([(0.5, 0.75)]), _batch([(0.5, 0.625)])],
        Holds,
        0.1875,
    ),
    ("a rise exactly at the least effect", _domain(), [_batch([(0.5, 0.625)])], Holds, 0.125),
    (
        "a rise too small names every case",
        _domain(),
        [_batch([(0.5, 0.5625)]), _batch([(0.5, 0.5)])],
        Violated,
        0.03125,
    ),
    ("a fall when a rise is claimed", _domain(), [_batch([(0.75, 0.5)])], Violated, -0.25),
    (
        "a fall when a fall is claimed",
        _domain(direction="decrease"),
        [_batch([(0.75, 0.5)])],
        Holds,
        -0.25,
    ),
    (
        "any change with no least effect",
        _domain(min_effect=0.0),
        [_batch([(0.5, 0.5), (0.5, 0.5)])],
        Holds,
        0.0,
    ),
]


@pytest.mark.parametrize(
    ("domain", "batches", "outcome", "statistic"),
    [pytest.param(*row[1:], id=row[0]) for row in _DECISIONS],
)
def test_differential_compares_the_signed_mean_difference_with_the_least_effect(
    domain: DifferentialDomain, batches: list[RunPair], outcome: type, statistic: float
) -> None:
    decided = _decide(domain, batches)

    assert (type(decided.outcome), decided.statistic) == (outcome, statistic)
    if isinstance(decided.outcome, Violated):
        assert {w.case_id for w in decided.outcome.witnesses} == {
            f"case-{index}" for index in range(len(batches))
        }


@pytest.mark.parametrize(
    "batch",
    [
        pytest.param(_batch([(0.5, 0.75)], factor="schedule"), id="another factor"),
        pytest.param(_batch([(0.5, 0.75)], levels=("sgd", "rmsprop")), id="another level"),
        pytest.param(_batch([(0.5, 0.75)], levels=("adam", "sgd")), id="swapped levels"),
    ],
)
def test_a_case_with_another_substitution_is_rejected(batch: RunPair) -> None:
    decided = _decide(_domain(), [_batch([(0.5, 0.75)]), batch])

    assert (decided.outcome, decided.basis) == (Inconclusive(), "rejected_cases")


def test_a_difference_too_large_for_a_float_is_out_of_range() -> None:
    decided = _decide(_domain(), [_batch([(-1.5e308, 1.5e308)])])

    assert (decided.outcome, decided.basis, decided.statistic) == (
        Inconclusive(),
        "numerical_range",
        None,
    )


_FINITE = st.floats(-1e300, 1e300)


@given(pairs=st.lists(st.tuples(_FINITE, _FINITE), min_size=1, max_size=8))
def test_the_reported_mean_is_the_exact_mean_difference(pairs: list[tuple[float, float]]) -> None:
    decided = _decide(_domain(), [_batch(list(pairs))])

    exact = statistics.mean(Fraction(sub) - Fraction(base) for base, sub in pairs)
    assert decided.statistic == float(exact)
    assert isinstance(decided.outcome, Holds) == (exact >= Fraction(0.125))


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"substituted_value": "sgd"}, id="no substitution"),
        pytest.param({"min_effect": -0.1}, id="a negative least effect"),
        pytest.param(
            {
                "controls": (
                    {
                        "rule": "paired_shift",
                        "control_id": "shift",
                        "direction": "increase",
                        "min_shift": 0.1,
                    },
                )
            },
            id="a paired shift without a reference",
        ),
    ],
)
def test_a_differential_domain_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _domain(**fields)


@st.composite
def _cases(draw: st.DrawFn) -> RunPair:
    value = st.one_of(st.sampled_from([0.25, 0.5, 0.75]), st.none())
    pairs = draw(st.lists(st.tuples(value, value), min_size=1, max_size=3))
    levels = draw(st.sampled_from([("sgd", "adam"), ("sgd", "adam"), ("sgd", "rmsprop")]))
    return _batch(pairs, levels=levels)


def test_differential_satisfies_the_monoid_laws() -> None:
    check_relation_laws(DIFFERENTIAL, _cases(), binding=_bound(_domain()))
