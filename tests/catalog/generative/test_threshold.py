"""`threshold`: under an imposed null the rejection rate stays in its band, beside a positive control.

A failed positive control withholds the decision even when the null rate is
in its band, and a case run under another null setting is rejected.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from aratest.ara import AraArtifact
from aratest.catalog.cases import ControlRuns, NullBatch, Run, SettingValue
from aratest.catalog.generative import (
    THRESHOLD,
    Band,
    PooledCountWithin,
    Reproduces,
    ThresholdDomain,
    ValueWithin,
)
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
- **Statement**: The test keeps its size under permuted labels.
- **Status**: supported
- **Falsification criteria**: The null rejection rate leaves the band.
- **Proof**: [E01]
- **Tags**: generative
"""

_POWER = ValueWithin(control_id="power", band=Band(lower=0.13))
_BAND = Band(lower=0.02, upper=0.085)


def _bound(domain: ThresholdDomain) -> Binding[ThresholdDomain, NullBatch]:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "logic").mkdir()
        (root / "logic" / "claims.md").write_text(_CLAIMS, encoding="utf-8")
        return THRESHOLD.bind("C01", domain, AraArtifact.load(root))


def _batch(
    rates: Sequence[float | None],
    *,
    power: float = 0.5,
    level: SettingValue = "permuted",
    run_level: SettingValue = "permuted",
    metric: str = "rejection_rate",
) -> NullBatch:
    def run(index: int, rate: float | None) -> Run:
        fields: dict[str, Any] = {"run_id": f"null-{index}", "repetition": index}
        fields["setting"] = {"labels": run_level}
        if rate is None:
            return Run(error="timed out", **fields)
        return Run(value=rate, **fields)

    return NullBatch(
        metric=metric,
        null_factor="labels",
        null_level=level,
        null_runs=tuple(run(index, rate) for index, rate in enumerate(rates)),
        controls=(ControlRuns(control_id="power", runs=(Run(run_id="power", value=power),)),),
    )


def _domain(**fields: Any) -> ThresholdDomain:
    return ThresholdDomain.model_validate(
        {
            "metric": "rejection_rate",
            "null_factor": "labels",
            "null_level": "permuted",
            "quantifier": "mean",
            "band": _BAND,
            "controls": (_POWER,),
            **fields,
        }
    )


def _decide(domain: ThresholdDomain, batches: list[NullBatch]) -> Decided:
    binding = _bound(domain)
    return THRESHOLD.fold(
        domain,
        [
            THRESHOLD.observe(binding, Case[NullBatch](case_id=f"case-{index}", value=batch))
            for index, batch in enumerate(batches)
        ],
    )


_DECISIONS: list[tuple[str, ThresholdDomain, list[NullBatch], type, tuple[str, ...]]] = [
    ("mean inside the band", _domain(), [_batch([0.05, 0.06]), _batch([0.04])], Holds, ()),
    ("mean on the lower edge", _domain(), [_batch([0.02, 0.02])], Holds, ()),
    ("mean on the upper edge", _domain(), [_batch([0.085])], Holds, ()),
    (
        "mean above the band names every case",
        _domain(),
        [_batch([0.05]), _batch([0.2])],
        Violated,
        ("case-0", "case-1"),
    ),
    (
        "each inside the band",
        _domain(quantifier="each"),
        [_batch([0.02, 0.085]), _batch([0.05])],
        Holds,
        (),
    ),
    (
        "each names the cases with a run outside",
        _domain(quantifier="each"),
        [_batch([0.05]), _batch([0.05, 0.01])],
        Violated,
        ("case-1",),
    ),
]


@pytest.mark.parametrize(
    ("domain", "batches", "outcome", "witnesses"),
    [pytest.param(*row[1:], id=row[0]) for row in _DECISIONS],
)
def test_threshold_compares_the_null_runs_with_the_band(
    domain: ThresholdDomain,
    batches: list[NullBatch],
    outcome: type,
    witnesses: tuple[str, ...],
) -> None:
    decided = _decide(domain, batches)

    assert type(decided.outcome) is outcome
    named = (
        tuple(w.case_id for w in decided.outcome.witnesses)
        if isinstance(decided.outcome, Violated)
        else ()
    )
    assert named == witnesses


@pytest.mark.parametrize(
    "batch",
    [
        pytest.param(_batch([0.05], level="shuffled", run_level="shuffled"), id="another level"),
        pytest.param(_batch([0.05], level=1, run_level=1), id="a level of another type"),
        pytest.param(_batch([0.05], run_level="original"), id="a run off the null level"),
    ],
)
def test_a_case_under_another_null_setting_is_rejected(batch: NullBatch) -> None:
    decided = _decide(_domain(), [_batch([0.05]), batch])

    assert (decided.outcome, decided.basis) == (Inconclusive(), "rejected_cases")


@given(rates=st.lists(st.floats(0.0, 1.0), min_size=1, max_size=10))
def test_the_reported_mean_is_the_exact_mean_of_the_null_runs(rates: list[float]) -> None:
    decided = _decide(_domain(), [_batch(rates)])

    assert decided.statistic == statistics.mean(rates)


@pytest.mark.parametrize(
    "controls",
    [
        pytest.param((), id="no control"),
        pytest.param(
            (Reproduces(control_id="seed", expected_evidence_digest="0" * 64),),
            id="only a reproduction control",
        ),
        pytest.param((ValueWithin(control_id="power", band=Band(upper=0.5)),), id="no lower bound"),
        pytest.param(
            (ValueWithin(control_id="power", band=Band(lower=0.0)),), id="a zero lower bound"
        ),
        pytest.param(
            (
                {
                    "rule": "paired_shift",
                    "control_id": "shift",
                    "direction": "increase",
                    "min_shift": 0.1,
                },
                _POWER,
            ),
            id="a paired shift without a reference",
        ),
        pytest.param(
            (
                PooledCountWithin(
                    control_id="detections", count=Band(lower=8, upper=34), trials=400
                ),
            ),
            id="only a null diagnostic",
        ),
    ],
)
def test_a_threshold_requires_a_positive_control(controls: tuple[Any, ...]) -> None:
    with pytest.raises(ValidationError):
        _domain(controls=controls)


@st.composite
def _cases(draw: st.DrawFn) -> NullBatch:
    rates = draw(
        st.lists(st.one_of(st.sampled_from([0.01, 0.05, 0.05, 0.2]), st.none()), max_size=3)
    )
    return _batch(
        rates or [0.05],
        power=draw(st.sampled_from([0.1, 0.5])),
        level=draw(st.sampled_from(["permuted", "permuted", "shuffled"])),
    )


@pytest.mark.parametrize("quantifier", ["mean", "each"])
def test_threshold_satisfies_the_monoid_laws(quantifier: str) -> None:
    domain = _domain(quantifier=quantifier)

    check_relation_laws(THRESHOLD, _cases(), binding=_bound(domain))
