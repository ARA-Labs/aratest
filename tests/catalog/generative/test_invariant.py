"""`invariant`: a statistic of reruns that vary a nuisance factor stays in its band or tolerance.

Decisions are exact: means and differences are rational, band edges are
inclusive, and a deviation equal to its tolerance is inconclusive. The
monoid laws hold over cases that mix every statistic's inputs, gate causes
included.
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
from aratest.catalog.cases import ControlRuns, Run, RunBatch
from aratest.catalog.generative import (
    INVARIANT,
    Band,
    InvariantDomain,
    InvariantStatistic,
    PairedShift,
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
- **Statement**: Varying the seed leaves the accuracy within its band.
- **Status**: supported
- **Falsification criteria**: The accuracy leaves the band.
- **Proof**: [E01]
- **Tags**: generative
"""

type _Treated = tuple[int, int, float | None]
"""A treatment run: its repetition, its seed, and its value (`None` for a failed run)."""


def _bound(domain: InvariantDomain) -> Binding[InvariantDomain, RunBatch]:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "logic").mkdir()
        (root / "logic" / "claims.md").write_text(_CLAIMS, encoding="utf-8")
        return INVARIANT.bind("C01", domain, AraArtifact.load(root))


def _batch(
    reference: list[float | None],
    treatment: list[_Treated],
    *,
    metric: str = "accuracy",
    controls: tuple[ControlRuns, ...] = (),
) -> RunBatch:
    """Reference run `i` has repetition `i`; a treatment run pairs with its repetition."""

    def run(run_id: str, value: float | None, **fields: Any) -> Run:
        if value is None:
            return Run(run_id=run_id, error="crashed", **fields)
        return Run(run_id=run_id, value=value, **fields)

    return RunBatch(
        metric=metric,
        reference=tuple(
            run(f"ref-{index}", value, repetition=index) for index, value in enumerate(reference)
        ),
        treatment=tuple(
            run(f"seed-{seed}-{repetition}", value, repetition=repetition, setting={"seed": seed})
            for repetition, seed, value in treatment
        ),
        controls=controls,
    )


def _decide(domain: InvariantDomain, batches: list[RunBatch]) -> Decided:
    binding = _bound(domain)
    return INVARIANT.fold(
        domain,
        [
            INVARIANT.observe(binding, Case[RunBatch](case_id=f"case-{index}", value=batch))
            for index, batch in enumerate(batches)
        ],
    )


def _domain(statistic: InvariantStatistic, **fields: Any) -> InvariantDomain:
    return InvariantDomain(metric="accuracy", statistic=statistic, **fields)


_POWER = (ValueWithin(control_id="power", band=Band(lower=0.5)),)


_BAND = Band(lower=0.5, upper=0.75)
_ALL = ("case-0", "case-1")


_DECISIONS: list[tuple[str, InvariantDomain, list[RunBatch], type, tuple[str, ...]]] = [
    (
        "mean inside the band",
        _domain("mean", band=_BAND),
        [_batch([0.5], [(0, 43, 0.75)]), _batch([0.625], [(0, 43, 0.625)])],
        Holds,
        (),
    ),
    (
        "mean on the lower edge",
        _domain("mean", band=_BAND),
        [_batch([0.5], [(0, 43, 0.5)])],
        Holds,
        (),
    ),
    (
        "mean on the upper edge",
        _domain("mean", band=_BAND),
        [_batch([0.75], [(0, 43, 0.75)])],
        Holds,
        (),
    ),
    (
        "mean above the band names every case",
        _domain("mean", band=_BAND),
        [_batch([0.75], [(0, 43, 0.75)]), _batch([0.75], [(0, 43, 1.0)])],
        Violated,
        _ALL,
    ),
    (
        "mean without the reference runs",
        _domain("mean", band=_BAND, include_reference=False),
        [_batch([0.0], [(0, 43, 0.625)])],
        Holds,
        (),
    ),
    (
        "mean with the reference runs",
        _domain("mean", band=_BAND),
        [_batch([0.0], [(0, 43, 0.625)])],
        Violated,
        ("case-0",),
    ),
    (
        "each run on an edge",
        _domain("each", band=_BAND),
        [_batch([0.5], [(0, 43, 0.75)]), _batch([0.625], [(0, 43, 0.5)])],
        Holds,
        (),
    ),
    (
        "each names only the cases with a run outside",
        _domain("each", band=_BAND),
        [_batch([0.5], [(0, 43, 0.75)]), _batch([0.625], [(0, 43, 0.875)])],
        Violated,
        ("case-1",),
    ),
    (
        "paired delta inside its band",
        _domain("paired_delta_mean", band=Band(lower=-0.125, upper=0.125)),
        [_batch([0.5], [(0, 43, 0.625), (0, 44, 0.375)])],
        Holds,
        (),
    ),
    (
        "paired delta outside its band names every case",
        _domain("paired_delta_mean", band=Band(upper=0.0)),
        [_batch([0.5], [(0, 43, 0.625)]), _batch([0.5], [(0, 43, 0.5)])],
        Violated,
        _ALL,
    ),
    (
        "paired delta without a band only reports",
        _domain("paired_delta_mean"),
        [_batch([0.5], [(0, 43, 0.625)])],
        Inconclusive,
        (),
    ),
    (
        "every pair agrees",
        _domain(
            "paired_agreement",
            relative_tolerance=0.125,
            absolute_tolerance=0.0,
            minimum_agreement=1.0,
        ),
        [_batch([1.0], [(0, 43, 1.125), (0, 44, 0.875)])],
        Holds,
        (),
    ),
    (
        "a disagreeing pair names its case",
        _domain(
            "paired_agreement",
            relative_tolerance=0.05,
            absolute_tolerance=0.0,
            minimum_agreement=1.0,
        ),
        [_batch([1.0], [(0, 43, 1.0)]), _batch([1.0], [(0, 43, 1.0625)])],
        Violated,
        ("case-1",),
    ),
    (
        "enough pairs agree",
        _domain(
            "paired_agreement",
            relative_tolerance=0.0,
            absolute_tolerance=0.0,
            minimum_agreement=0.5,
        ),
        [_batch([1.0], [(0, 43, 1.0), (0, 44, 2.0)])],
        Holds,
        (),
    ),
    (
        "deviation below the tolerance",
        _domain("max_deviation", absolute_tolerance=0.125),
        [_batch([0.5], [(0, 43, 0.5625)])],
        Holds,
        (),
    ),
    (
        "deviation exactly at the tolerance",
        _domain("max_deviation", absolute_tolerance=0.125),
        [_batch([0.5], [(0, 43, 0.625)])],
        Inconclusive,
        (),
    ),
    (
        "deviation above the tolerance names the cases attaining it",
        _domain("max_deviation", absolute_tolerance=0.125),
        [
            _batch([0.5], [(0, 43, 0.75)]),
            _batch([0.5], [(0, 43, 0.25)]),
            _batch([0.5], [(0, 43, 0.6875)]),
        ],
        Violated,
        _ALL,
    ),
]


@pytest.mark.parametrize(
    ("domain", "batches", "outcome", "witnesses"),
    [pytest.param(*row[1:], id=row[0]) for row in _DECISIONS],
)
def test_invariant_decides_each_statistic(
    domain: InvariantDomain,
    batches: list[RunBatch],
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
    ("statistic", "fields", "reported"),
    [
        ("mean", {"band": _BAND}, 0.5625),
        ("paired_delta_mean", {}, 0.125),
        (
            "paired_agreement",
            {"relative_tolerance": 0.0, "absolute_tolerance": 0.0, "minimum_agreement": 0.5},
            0.5,
        ),
        ("max_deviation", {"absolute_tolerance": 0.5}, 0.25),
        ("each", {"band": _BAND}, None),
    ],
)
def test_the_statistic_is_typed_and_each_has_none(
    statistic: InvariantStatistic, fields: dict[str, Any], reported: float | None
) -> None:
    batch = _batch([0.5, 0.5], [(0, 43, 0.5), (1, 43, 0.75)])

    assert _decide(_domain(statistic, **fields), [batch]).statistic == reported


@pytest.mark.parametrize(
    ("values", "band", "outcome"),
    [
        # 1e16 + 1 - 1e16 cancels to 0 in float, but the exact mean is 1/3.
        ([1e16, 1.0, -1e16], Band(upper=0.0), Violated),
        # (0.1 + 0.2) / 2 reports as 0.15, yet lies just above the float 0.15.
        ([0.1, 0.2], Band(upper=0.15), Violated),
        ([0.1, 0.2], Band(lower=0.15), Holds),
    ],
)
def test_bands_compare_the_exact_mean_not_its_rounding(
    values: list[float], band: Band, outcome: type
) -> None:
    batch = _batch([values[0]], [(0, 43 + index, value) for index, value in enumerate(values[1:])])

    decided = _decide(_domain("mean", band=band), [batch])

    assert type(decided.outcome) is outcome
    assert decided.statistic == statistics.mean(values)


_FINITE = st.floats(allow_nan=False, allow_infinity=False)


@given(values=st.lists(_FINITE, min_size=2, max_size=12))
def test_the_reported_mean_is_the_exact_mean_of_the_runs(values: list[float]) -> None:
    batch = _batch([values[0]], [(0, 43 + index, value) for index, value in enumerate(values[1:])])

    decided = _decide(_domain("mean", band=Band(lower=0.0)), [batch])

    assert decided.statistic == statistics.mean(values)
    assert isinstance(decided.outcome, Holds) == (sum(map(Fraction, values)) >= 0)


@pytest.mark.parametrize("statistic", ["paired_delta_mean", "max_deviation"])
def test_a_difference_too_large_for_a_float_is_out_of_range(statistic: InvariantStatistic) -> None:
    fields: dict[str, Any] = {"absolute_tolerance": 1.0} if statistic == "max_deviation" else {}
    batch = _batch([-1.5e308], [(0, 43, 1.5e308)])

    decided = _decide(_domain(statistic, **fields), [batch])

    assert (decided.outcome, decided.basis, decided.statistic) == (
        Inconclusive(),
        "numerical_range",
        None,
    )


def test_treatments_of_several_settings_share_one_reference_and_cases_stay_independent() -> None:
    domain = _domain("paired_delta_mean", band=Band(lower=0.25, upper=0.25))
    shared = _batch([0.5], [(0, 43, 0.625), (0, 44, 0.625)])
    other = _batch([0.5], [(0, 43, 1.0), (0, 44, 1.0)])

    decided = _decide(domain, [shared, shared, other])

    # Deltas 1/8 four times and 1/2 twice average 1/4; counting the repeated case once
    # would average 5/16.
    assert (type(decided.outcome), decided.statistic) == (Holds, 0.25)


@pytest.mark.parametrize(
    "batch",
    [
        pytest.param(_batch([0.5], [(1, 43, 0.5)]), id="no reference partner"),
        pytest.param(_batch([None], [(0, 43, 0.5)]), id="a failed reference partner"),
        pytest.param(_batch([0.5], [(0, 43, None)]), id="a failed treatment run"),
    ],
)
def test_an_unpaired_or_failed_pair_never_passes(batch: RunBatch) -> None:
    domain = _domain("paired_delta_mean", band=Band(lower=-1.0, upper=1.0))

    decided = _decide(domain, [batch])

    assert (decided.outcome, decided.basis) == (Inconclusive(), "incomplete_runs")


def _shift_control(*runs: tuple[int, float, str]) -> ControlRuns:
    return ControlRuns(
        control_id="degraded",
        runs=tuple(
            Run(run_id=f"degraded-{index}", repetition=rep, value=value, setting={"labels": tag})
            for index, (rep, value, tag) in enumerate(runs)
        ),
    )


_SHIFT = PairedShift(
    control_id="degraded",
    direction="decrease",
    min_shift=0.125,
    reference_within=Band(lower=0.5, upper=1.0),
    control_within=Band(lower=0.0, upper=0.25),
)


@pytest.mark.parametrize(
    ("control", "passes"),
    [
        pytest.param(_shift_control((0, 0.25, "a"), (1, 0.0, "a")), True, id="every key drops"),
        pytest.param(_shift_control((0, 0.25, "a")), False, id="a reference key unmatched"),
        pytest.param(
            _shift_control((0, 0.25, "a"), (1, 0.0, "a"), (2, 0.0, "a")),
            False,
            id="a control key without a reference",
        ),
        pytest.param(
            _shift_control((0, 0.25, "a"), (0, 0.0, "b"), (1, 0.0, "a")),
            False,
            id="an ambiguous control pairing",
        ),
        pytest.param(
            _shift_control((0, 0.5, "a"), (1, 0.0, "a")), False, id="a control outside its band"
        ),
        pytest.param(
            _shift_control((0, 0.25, "a"), (1, 0.5625, "a")),
            False,
            id="a shift too small",
        ),
    ],
)
def test_a_paired_shift_control_pairs_every_reference_run(
    control: ControlRuns, passes: bool
) -> None:
    domain = _domain("mean", band=Band(lower=0.0), controls=(_SHIFT,))
    batch = _batch([0.625, 0.625], [(0, 43, 0.625)], controls=(control,))

    decided = _decide(domain, [batch])

    assert decided.basis == ("within_band" if passes else "controls_failed")


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"statistic": "mean"}, id="mean without a band"),
        pytest.param({"statistic": "each"}, id="each without a band"),
        pytest.param(
            {"statistic": "mean", "band": _BAND, "absolute_tolerance": 0.1},
            id="mean with a tolerance",
        ),
        pytest.param(
            {"statistic": "paired_agreement", "relative_tolerance": 0.1}, id="agreement incomplete"
        ),
        pytest.param(
            {"statistic": "max_deviation", "absolute_tolerance": 0.0}, id="zero max deviation"
        ),
        pytest.param(
            {"statistic": "max_deviation", "absolute_tolerance": 0.1, "band": _BAND},
            id="max deviation with a band",
        ),
        pytest.param(
            {"statistic": "paired_delta_mean", "include_reference": False},
            id="a paired statistic without its reference",
        ),
        pytest.param(
            {
                "statistic": "paired_agreement",
                "relative_tolerance": 0.1,
                "absolute_tolerance": 0.0,
                "minimum_agreement": 1.5,
            },
            id="agreement above one",
        ),
        pytest.param(
            {"statistic": "mean", "band": _BAND, "controls": (_SHIFT, _SHIFT)},
            id="a control required twice",
        ),
        pytest.param(
            {"statistic": "mean", "band": {"lower": 1.0, "upper": 0.0}}, id="an inverted band"
        ),
        pytest.param({"statistic": "mean", "band": {}}, id="a band without bounds"),
    ],
)
def test_a_domain_requires_exactly_what_its_statistic_reads(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        InvariantDomain.model_validate({"metric": "accuracy", **fields})


_VALUE = st.sampled_from([0.25, 0.5, 0.625, 0.75, 1.0])


@st.composite
def _cases(draw: st.DrawFn) -> RunBatch:
    """A batch whose runs may fail, pair or not, and carry the required control or not."""

    reference = draw(st.lists(st.one_of(_VALUE, st.none()), min_size=1, max_size=2))
    treatment = draw(
        st.lists(
            st.tuples(st.integers(0, 2), st.sampled_from([43, 44]), st.one_of(_VALUE, st.none())),
            min_size=1,
            max_size=3,
            unique_by=lambda run: (run[0], run[1]),
        )
    )
    controls = draw(
        st.sampled_from(
            [
                (),
                (ControlRuns(control_id="power", runs=(Run(run_id="power", value=0.75),)),),
                (ControlRuns(control_id="power", runs=(Run(run_id="power", value=0.25),)),),
            ]
        )
    )
    metric = draw(st.sampled_from(["accuracy", "accuracy", "loss"]))
    return _batch(reference, treatment, metric=metric, controls=controls)


_LAW_DOMAINS = [
    _domain("mean", band=_BAND, controls=_POWER),
    _domain("each", band=_BAND, include_reference=False, controls=_POWER),
    _domain("paired_delta_mean", band=Band(lower=0.0), controls=_POWER),
    _domain(
        "paired_agreement",
        relative_tolerance=0.1,
        absolute_tolerance=0.0,
        minimum_agreement=0.5,
        controls=_POWER,
    ),
    _domain("max_deviation", absolute_tolerance=0.25, controls=_POWER),
]


@pytest.mark.parametrize("domain", _LAW_DOMAINS, ids=lambda domain: domain.statistic)
def test_invariant_satisfies_the_monoid_laws(domain: InvariantDomain) -> None:
    check_relation_laws(INVARIANT, _cases(), binding=_bound(domain))
