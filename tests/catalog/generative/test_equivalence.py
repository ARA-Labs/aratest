"""`equivalence`: a substitution changes a paired rate by less than a margin, by an exact interval.

The union-bound interval of the two discordance probabilities decides:
inside the margin holds, beyond it is violated, and an interval that crosses
or touches the margin is inconclusive. An endpoint within `1e-9` of the
margin is inconclusive too, as a numerical safeguard.
"""

from __future__ import annotations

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
from aratest.catalog.generative import EQUIVALENCE, EquivalenceDomain, clopper_pearson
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
- **Statement**: The paper's temperature leaves the test's power unchanged.
- **Status**: supported
- **Falsification criteria**: The power changes by at least five points.
- **Proof**: [E01]
- **Tags**: generative
"""

_N = 400


def _bound(domain: EquivalenceDomain) -> Binding[EquivalenceDomain, RunPair]:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "logic").mkdir()
        (root / "logic" / "claims.md").write_text(_CLAIMS, encoding="utf-8")
        return EQUIVALENCE.bind("C01", domain, AraArtifact.load(root))


def _pair(
    outcomes: list[tuple[float, float]],
    *,
    unit: int = 0,
    levels: tuple[SettingValue, SettingValue] = ("released", "paper"),
    failed: bool = False,
) -> RunPair:
    """One pair whose aligned samples are `(substituted, baseline)` outcomes."""

    sample_ids = tuple(f"draw-{index}" for index in range(len(outcomes)))

    def run(arm: str, level: SettingValue, samples: tuple[float, ...]) -> Run:
        fields: dict[str, Any] = {
            "run_id": f"{arm}-{unit}",
            "unit": unit,
            "setting": {"temperature": level},
        }
        if failed and arm == "paper":
            return Run(error="timed out", **fields)
        return Run(
            value=sum(samples) / len(samples), samples=samples, sample_ids=sample_ids, **fields
        )

    return RunPair(
        metric="rejected",
        factor="temperature",
        baseline_value=levels[0],
        substituted_value=levels[1],
        pairs=(
            UnitPair(
                unit=unit,
                baseline=run("released", levels[0], tuple(base for _, base in outcomes)),
                substituted=run("paper", levels[1], tuple(sub for sub, _ in outcomes)),
            ),
        ),
    )


def _table(n10: int, n01: int, *, n11: int = 0, n: int = _N) -> list[RunPair]:
    """Two cases whose aligned samples together hold the given joint counts."""

    outcomes = (
        [(1.0, 1.0)] * n11
        + [(1.0, 0.0)] * n10
        + [(0.0, 1.0)] * n01
        + [(0.0, 0.0)] * (n - n11 - n10 - n01)
    )
    half = len(outcomes) // 2
    return [_pair(outcomes[:half], unit=0), _pair(outcomes[half:], unit=1)]


def _domain(**fields: Any) -> EquivalenceDomain:
    return EquivalenceDomain.model_validate(
        {
            "metric": "rejected",
            "factor": "temperature",
            "baseline_value": "released",
            "substituted_value": "paper",
            "margin": 0.05,
            **fields,
        }
    )


def _decide(domain: EquivalenceDomain, batches: list[RunPair]) -> Decided:
    binding = _bound(domain)
    return EQUIVALENCE.fold(
        domain,
        [
            EQUIVALENCE.observe(binding, Case[RunPair](case_id=f"case-{index}", value=batch))
            for index, batch in enumerate(batches)
        ],
    )


def _upper(n10: int, n01: int) -> float:
    """The union-bound upper endpoint at the default confidence."""

    return clopper_pearson(n10, _N, 0.975)[1] - clopper_pearson(n01, _N, 0.975)[0]


_DECISIONS: list[tuple[str, EquivalenceDomain, list[RunPair], type, str]] = [
    ("no discordance", _domain(), _table(0, 0), Holds, "equivalent"),
    ("balanced discordance", _domain(), _table(5, 5, n11=100), Holds, "equivalent"),
    ("materially lower", _domain(), _table(0, 100), Violated, "materially_lower"),
    ("materially higher", _domain(), _table(100, 0), Violated, "materially_higher"),
    ("crossing the margin", _domain(), _table(10, 20), Inconclusive, "insufficient_precision"),
    (
        "touching the margin",
        _domain(margin=_upper(5, 5)),
        _table(5, 5),
        Inconclusive,
        "numerical_guard",
    ),
    (
        "within the numerical guard of the margin",
        _domain(margin=_upper(5, 5) + 5e-10),
        _table(5, 5),
        Inconclusive,
        "numerical_guard",
    ),
    (
        "just beyond the numerical guard",
        _domain(margin=_upper(5, 5) + 2e-9),
        _table(5, 5),
        Holds,
        "equivalent",
    ),
]


@pytest.mark.parametrize(
    ("domain", "batches", "outcome", "basis"),
    [pytest.param(*row[1:], id=row[0]) for row in _DECISIONS],
)
def test_equivalence_compares_the_union_bound_interval_with_the_margin(
    domain: EquivalenceDomain, batches: list[RunPair], outcome: type, basis: str
) -> None:
    decided = _decide(domain, batches)

    assert (type(decided.outcome), decided.basis) == (outcome, basis)
    if isinstance(decided.outcome, Violated):
        assert [w.case_id for w in decided.outcome.witnesses] == ["case-0", "case-1"]


@given(
    st.lists(
        st.tuples(st.sampled_from([0.0, 1.0]), st.sampled_from([0.0, 1.0])),
        min_size=1,
        max_size=40,
    )
)
def test_the_statistic_is_the_exact_paired_change_in_rate(
    outcomes: list[tuple[float, float]],
) -> None:
    n10 = outcomes.count((1.0, 0.0))
    n01 = outcomes.count((0.0, 1.0))

    decided = _decide(_domain(), [_pair(outcomes)])

    assert decided.statistic == float(Fraction(n10 - n01, len(outcomes)))


@pytest.mark.parametrize(
    "levels",
    [("released", "warm"), ("paper", "released"), (0, "paper")],
)
def test_a_case_with_other_levels_is_rejected(levels: tuple[SettingValue, SettingValue]) -> None:
    decided = _decide(_domain(), [*_table(0, 0), _pair([(1.0, 1.0)], unit=2, levels=levels)])

    assert (decided.outcome, decided.basis) == (Inconclusive(), "rejected_cases")


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"margin": 0.0}, id="a zero margin"),
        pytest.param({"confidence": 0.5}, id="a confidence at one half"),
        pytest.param({"confidence": 1.0}, id="a confidence of one"),
        pytest.param({"substituted_value": "released"}, id="no substitution"),
    ],
)
def test_an_equivalence_domain_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _domain(**fields)


@st.composite
def _cases(draw: st.DrawFn) -> RunPair:
    outcomes = draw(
        st.lists(
            st.tuples(st.sampled_from([0.0, 1.0]), st.sampled_from([0.0, 1.0])),
            min_size=1,
            max_size=6,
        )
    )
    levels = draw(st.sampled_from([("released", "paper"), ("released", "paper"), ("a", "b")]))
    return _pair(outcomes, levels=levels, failed=draw(st.booleans()))


def test_equivalence_satisfies_the_monoid_laws() -> None:
    check_relation_laws(EQUIVALENCE, _cases(), binding=_bound(_domain(margin=0.5)))
