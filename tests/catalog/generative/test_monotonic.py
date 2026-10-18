"""`monotonic`: the metric moves one way along a swept setting, up to a tolerated backslide.

Runs sharing an axis value are averaged exactly, so the decision does not
depend on their order; a backslide equal to the tolerance is inconclusive.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from hypothesis import strategies as st
from pydantic import ValidationError

from aratest.ara import AraArtifact
from aratest.catalog.cases import ControlRuns, Run, RunBatch, SettingValue
from aratest.catalog.generative import MONOTONIC, Band, MonotonicDomain, ValueWithin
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
- **Statement**: Accuracy rises with the training budget.
- **Status**: supported
- **Falsification criteria**: Accuracy falls as the budget grows.
- **Proof**: [E01]
- **Tags**: generative
"""


def _bound(domain: MonotonicDomain) -> Binding[MonotonicDomain, RunBatch]:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "logic").mkdir()
        (root / "logic" / "claims.md").write_text(_CLAIMS, encoding="utf-8")
        return MONOTONIC.bind("C01", domain, AraArtifact.load(root))


def _batch(
    points: list[tuple[SettingValue | None, float | None]],
    *,
    reference_budget: SettingValue | None = None,
    controls: tuple[ControlRuns, ...] = (),
) -> RunBatch:
    """Treatment run `i` sets `budget` to the point's axis value (absent for `None`)."""

    def run(run_id: str, budget: SettingValue | None, value: float | None, **fields: Any) -> Run:
        setting = {} if budget is None else {"budget": budget}
        if value is None:
            return Run(run_id=run_id, error="crashed", setting=setting, **fields)
        return Run(run_id=run_id, value=value, setting=setting, **fields)

    return RunBatch(
        metric="accuracy",
        reference=(run("reference", reference_budget, 0.5),),
        treatment=tuple(
            run(f"run-{index}", budget, value, repetition=index)
            for index, (budget, value) in enumerate(points)
        ),
        controls=controls,
    )


def _domain(**fields: Any) -> MonotonicDomain:
    return MonotonicDomain.model_validate(
        {
            "metric": "accuracy",
            "axis": "budget",
            "direction": "non_decreasing",
            "tolerance": 0.125,
            "include_reference": False,
            **fields,
        }
    )


def _decide(domain: MonotonicDomain, batches: list[RunBatch]) -> Decided:
    binding = _bound(domain)
    return MONOTONIC.fold(
        domain,
        [
            MONOTONIC.observe(binding, Case[RunBatch](case_id=f"case-{index}", value=batch))
            for index, batch in enumerate(batches)
        ],
    )


_DECISIONS: list[tuple[str, MonotonicDomain, list[RunBatch], type, tuple[str, ...], str]] = [
    (
        "rising",
        _domain(),
        [_batch([(1, 0.5), (2, 0.625)]), _batch([(3, 0.75)])],
        Holds,
        (),
        "within_tolerance",
    ),
    (
        "a backslide below the tolerance",
        _domain(),
        [_batch([(1, 0.5), (2, 0.4375), (3, 0.75)])],
        Holds,
        (),
        "within_tolerance",
    ),
    (
        "a backslide exactly at the tolerance",
        _domain(),
        [_batch([(1, 0.75), (2, 0.625)])],
        Inconclusive,
        (),
        "at_tolerance",
    ),
    (
        "a backslide above the tolerance names the cases around it",
        _domain(),
        [_batch([(1, 0.5)]), _batch([(2, 0.875)]), _batch([(3, 0.5)]), _batch([(4, 0.875)])],
        Violated,
        ("case-1", "case-2"),
        "beyond_tolerance",
    ),
    (
        "falling, when falling is claimed",
        _domain(direction="non_increasing"),
        [_batch([(1, 0.875), (2.5, 0.5)])],
        Holds,
        (),
        "within_tolerance",
    ),
    (
        "rising, when falling is claimed",
        _domain(direction="non_increasing"),
        [_batch([(1, 0.5), (2.5, 0.875)])],
        Violated,
        ("case-0",),
        "beyond_tolerance",
    ),
    (
        "runs sharing an axis value are averaged",
        _domain(),
        [_batch([(1, 0.5), (1, 1.0), (2, 0.75)])],
        Holds,
        (),
        "within_tolerance",
    ),
    (
        "one axis value cannot show a direction",
        _domain(),
        [_batch([(1, 0.5), (1.0, 0.25)])],
        Inconclusive,
        (),
        "too_few_levels",
    ),
    (
        "reference runs are read when included",
        _domain(include_reference=True),
        [_batch([(1, 0.25), (2, 0.375)], reference_budget=0)],
        Violated,
        ("case-0",),
        "beyond_tolerance",
    ),
]


@pytest.mark.parametrize(
    ("domain", "batches", "outcome", "witnesses", "basis"),
    [pytest.param(*row[1:], id=row[0]) for row in _DECISIONS],
)
def test_monotonic_compares_the_worst_backslide_with_the_tolerance(
    domain: MonotonicDomain,
    batches: list[RunBatch],
    outcome: type,
    witnesses: tuple[str, ...],
    basis: str,
) -> None:
    decided = _decide(domain, batches)

    assert (type(decided.outcome), decided.basis) == (outcome, basis)
    named = (
        tuple(w.case_id for w in decided.outcome.witnesses)
        if isinstance(decided.outcome, Violated)
        else ()
    )
    assert named == witnesses


def test_the_statistic_is_the_worst_backslide() -> None:
    decided = _decide(_domain(), [_batch([(1, 0.75), (2, 0.5), (3, 0.625)])])

    assert decided.statistic == 0.25


@pytest.mark.parametrize(
    "batch",
    [
        pytest.param(_batch([(1, 0.5), (None, 0.75)]), id="a run without the axis"),
        pytest.param(_batch([(1, 0.5), ("2", 0.75)]), id="a text axis value"),
        pytest.param(_batch([(1, 0.5), (True, 0.75)]), id="a boolean axis value"),
    ],
)
def test_a_case_without_a_numeric_axis_is_rejected(batch: RunBatch) -> None:
    decided = _decide(_domain(), [_batch([(0, 0.25)]), batch])

    assert (decided.outcome, decided.basis) == (Inconclusive(), "rejected_cases")


def test_a_reference_without_the_axis_is_rejected_only_when_read() -> None:
    batch = _batch([(1, 0.5), (2, 0.75)])

    assert _decide(_domain(include_reference=True), [batch]).basis == "rejected_cases"
    assert _decide(_domain(), [batch]).basis == "within_tolerance"


@pytest.mark.parametrize("tolerance", [0.0, -0.125, float("inf")])
def test_the_tolerance_is_positive_and_finite(tolerance: float) -> None:
    with pytest.raises(ValidationError):
        _domain(tolerance=tolerance)


_POWER = (ValueWithin(control_id="power", band=Band(lower=0.5)),)


@st.composite
def _cases(draw: st.DrawFn) -> RunBatch:
    points = draw(
        st.lists(
            st.tuples(
                st.one_of(st.sampled_from([1, 2, 2.0, 3]), st.just("x"), st.none()),
                st.one_of(st.sampled_from([0.25, 0.5, 0.75]), st.none()),
            ),
            min_size=1,
            max_size=3,
        )
    )
    controls = draw(
        st.sampled_from(
            [
                (),
                (ControlRuns(control_id="power", runs=(Run(run_id="power", value=0.75),)),),
            ]
        )
    )
    return _batch(points, controls=controls)


def test_monotonic_satisfies_the_monoid_laws() -> None:
    domain = _domain(controls=_POWER)

    check_relation_laws(MONOTONIC, _cases(), binding=_bound(domain))
