"""The shared control gate, run against every generative relation.

Every row gives `Inconclusive` with the gate's basis and no statistic, for
each of the five relations: no observed case, a case with another metric, a
failed, missing, or unreproduced control, and a run with an error. When
several causes are present, the first in precedence order wins.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from pydantic import BaseModel

from aratest.ara import AraArtifact
from aratest.catalog.cases import ControlRuns, NullBatch, Run, RunBatch, RunPair, UnitPair
from aratest.catalog.generative import (
    DIFFERENTIAL,
    EQUIVALENCE,
    INVARIANT,
    MONOTONIC,
    THRESHOLD,
    Band,
    DifferentialDomain,
    EquivalenceDomain,
    InvariantDomain,
    MonotonicDomain,
    Reproduces,
    ThresholdDomain,
    ValueWithin,
)
from aratest.claims import Case, Decided, Inconclusive

_CLAIMS = """# Claims

## C01: claim C01
- **Statement**: The statement of C01.
- **Status**: supported
- **Falsification criteria**: The comparison fails.
- **Proof**: [E01]
- **Tags**: generative
"""

_CONTROLS = (
    ValueWithin(control_id="power", band=Band(lower=0.5)),
    Reproduces(control_id="seed-42", expected_samples=(1.0, 0.0), expected_sample_ids=("a", "b")),
)


@dataclass(frozen=True)
class _Variant:
    """How one case departs from a case every relation accepts."""

    metric: str = "rate"
    power: float | None = 0.8
    reproduced: bool | None = True
    failed_run: bool = False
    samples: tuple[float, ...] = (0.0, 1.0)


def _controls(variant: _Variant) -> tuple[ControlRuns, ...]:
    controls = []
    if variant.reproduced is not None:
        samples = (1.0, 0.0) if variant.reproduced else (0.0, 0.0)
        controls.append(
            ControlRuns(
                control_id="seed-42",
                runs=(Run(run_id="seed-42", value=0.5, samples=samples, sample_ids=("a", "b")),),
            )
        )
    if variant.power is not None:
        controls.append(
            ControlRuns(control_id="power", runs=(Run(run_id="power", value=variant.power),))
        )
    return tuple(controls)


def _arm_run(run_id: str, variant: _Variant, **fields: Any) -> Run:
    if variant.failed_run:
        return Run(run_id=run_id, error="out of memory", **fields)
    sample_ids = ("x", "y")[: len(variant.samples)]
    return Run(run_id=run_id, value=0.05, samples=variant.samples, sample_ids=sample_ids, **fields)


def _run_batch(variant: _Variant) -> RunBatch:
    return RunBatch(
        metric=variant.metric,
        reference=(Run(run_id="ref", value=0.05, setting={"lr": 1}),),
        treatment=(_arm_run("treated", variant, setting={"lr": 2}),),
        controls=_controls(variant),
    )


def _null_batch(variant: _Variant) -> NullBatch:
    return NullBatch(
        metric=variant.metric,
        null_factor="labels",
        null_level="permuted",
        null_runs=(_arm_run("null", variant, setting={"labels": "permuted"}),),
        controls=_controls(variant),
    )


def _run_pair(variant: _Variant) -> RunPair:
    return RunPair(
        metric=variant.metric,
        factor="temperature",
        baseline_value="released",
        substituted_value="paper",
        pairs=(
            UnitPair(
                unit="parent-1",
                baseline=Run(
                    run_id="base",
                    unit="parent-1",
                    setting={"temperature": "released"},
                    value=0.05,
                    samples=variant.samples,
                    sample_ids=("x", "y")[: len(variant.samples)],
                ),
                substituted=_arm_run(
                    "sub", variant, unit="parent-1", setting={"temperature": "paper"}
                ),
            ),
        ),
        controls=_controls(variant),
    )


type _Fold = Callable[[Sequence[_Variant]], Decided]


def _folder[D: BaseModel, C: BaseModel, S](
    relation: Any, domain: D, make: Callable[[_Variant], C]
) -> _Fold:
    def fold(variants: Sequence[_Variant]) -> Decided:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "logic").mkdir()
            (root / "logic" / "claims.md").write_text(_CLAIMS, encoding="utf-8")
            binding = relation.bind("C01", domain, AraArtifact.load(root))
        states = [
            relation.observe(binding, Case[Any](case_id=f"case-{index}", value=make(variant)))
            for index, variant in enumerate(variants)
        ]
        decided: Decided = relation.fold(domain, states)
        return decided

    return fold


_RELATIONS: dict[str, _Fold] = {
    "invariant": _folder(
        INVARIANT,
        InvariantDomain(
            metric="rate", statistic="mean", band=Band(lower=0.0, upper=1.0), controls=_CONTROLS
        ),
        _run_batch,
    ),
    "monotonic": _folder(
        MONOTONIC,
        MonotonicDomain(
            metric="rate",
            axis="lr",
            direction="non_decreasing",
            tolerance=0.5,
            controls=_CONTROLS,
        ),
        _run_batch,
    ),
    "threshold": _folder(
        THRESHOLD,
        ThresholdDomain(
            metric="rate",
            null_factor="labels",
            null_level="permuted",
            quantifier="mean",
            band=Band(lower=0.0, upper=1.0),
            controls=_CONTROLS,
        ),
        _null_batch,
    ),
    "differential": _folder(
        DIFFERENTIAL,
        DifferentialDomain(
            metric="rate",
            factor="temperature",
            baseline_value="released",
            substituted_value="paper",
            direction="increase",
            min_effect=0.0,
            controls=_CONTROLS,
        ),
        _run_pair,
    ),
    "equivalence": _folder(
        EQUIVALENCE,
        EquivalenceDomain(
            metric="rate",
            factor="temperature",
            baseline_value="released",
            substituted_value="paper",
            margin=0.9,
            controls=_CONTROLS,
        ),
        _run_pair,
    ),
}

_GATE_ROWS: list[tuple[str, tuple[_Variant, ...], str]] = [
    ("no case", (), "no_cases"),
    ("another metric", (_Variant(), _Variant(metric="loss")), "rejected_cases"),
    ("a failed control", (_Variant(), _Variant(power=0.2)), "controls_failed"),
    ("a missing control", (_Variant(power=None),), "controls_failed"),
    ("an unreproduced baseline", (_Variant(reproduced=False),), "baseline_not_reproduced"),
    ("a missing reproduction", (_Variant(), _Variant(reproduced=None)), "baseline_not_reproduced"),
    ("a failed run", (_Variant(), _Variant(failed_run=True)), "incomplete_runs"),
    (
        "rejection before every other cause",
        (_Variant(metric="loss"), _Variant(power=0.2, reproduced=False, failed_run=True)),
        "rejected_cases",
    ),
    (
        "reproduction before a failed control",
        (_Variant(power=0.2, failed_run=True), _Variant(reproduced=False)),
        "baseline_not_reproduced",
    ),
    (
        "a failed control before a failed run",
        (_Variant(failed_run=True), _Variant(power=None)),
        "controls_failed",
    ),
]


@pytest.mark.parametrize("kind", sorted(_RELATIONS))
@pytest.mark.parametrize(
    ("variants", "basis"),
    [pytest.param(variants, basis, id=row) for row, variants, basis in _GATE_ROWS],
)
def test_the_gate_withholds_a_decision_with_its_basis_and_no_statistic(
    kind: str, variants: tuple[_Variant, ...], basis: str
) -> None:
    decided = _RELATIONS[kind](variants)

    assert (decided.outcome, decided.basis, decided.statistic) == (Inconclusive(), basis, None)


@pytest.mark.parametrize("kind", sorted(_RELATIONS))
def test_a_case_the_gate_admits_reaches_a_decision(kind: str) -> None:
    decided = _RELATIONS[kind]((_Variant(), _Variant()))

    assert decided.basis not in {
        "no_cases",
        "rejected_cases",
        "baseline_not_reproduced",
        "controls_failed",
        "incomplete_runs",
    }


@pytest.mark.parametrize("samples", [(0.5, 1.0), ()])
def test_samples_that_are_absent_or_not_binary_reject_an_equivalence_case(
    samples: tuple[float, ...],
) -> None:
    variant = _Variant(samples=samples)

    decided = _RELATIONS["equivalence"]((_Variant(), variant))

    assert (decided.outcome, decided.basis, decided.statistic) == (
        Inconclusive(),
        "rejected_cases",
        None,
    )
