"""Each reported relation decides the outcome, refined verdict, and witnesses its ladder defines.

Every row builds a small measurement set in memory, resolves the domain's
cases with the relation's own `resolve`, observes them against a framework
`Binding`, and folds. Witnesses are compared by the positions their case IDs
name.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from typing import Any, Protocol, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import BaseModel

from aratest.catalog.reported import (
    BEST_BASELINE_CONSISTENCY,
    COMPARATIVE,
    COMPOUND_CONSISTENCY,
    CONSISTENCY,
    BestBaselineConsistencyDomain,
    CellPair,
    ComparativeDomain,
    Comparator,
    CompoundConsistencyDomain,
    ConsistencyDomain,
    OrdinaryComparator,
    ReportedPairing,
    id_outcome,
    pair_outcome,
)
from aratest.claims import (
    Binding,
    Measurement,
    MeasurementSet,
    MonoidalRelation,
    SourceRef,
    Violated,
)

type Row = tuple[str, float, float, bool]
"""`(coordinates as "axis=value,axis=value", value, precision, approximate)`."""


def _measurement(
    at: Mapping[str, str], value: float, precision: float = 1.0, approximate: bool = False
) -> Measurement:
    return Measurement(
        metric="acc",
        at=dict(at),
        value=value,
        precision=precision,
        approximate=approximate,
        source=SourceRef(kind="table", path="evidence/tables/t.md", raw=repr(value)),
    )


def _cells(rows: Sequence[Row]) -> MeasurementSet:
    measurements = []
    for coordinates, value, precision, approximate in rows:
        at = dict(pair.split("=") for pair in coordinates.split(","))
        measurements.append(_measurement(at, value, precision, approximate))
    return MeasurementSet(measurements=tuple(measurements))


class _Reported(MonoidalRelation[Any, CellPair, Any], ReportedPairing[Any], Protocol):
    """A reported relation: a relation in monoid form that resolves its own cases."""


def _decide(
    relation: _Reported,
    domain: BaseModel,
    measurements: MeasurementSet,
    *,
    statement: str = "",
    conditions: str | None = None,
    keep: Sequence[str] | None = None,
) -> tuple[str, str | None, list[list[list[str]]]]:
    """The outcome tag, refinement label, and witness positions of the resolved cases.

    `keep`, when given, observes only the cases whose ID contains one of its
    strings.
    """

    resolution = relation.resolve(domain, measurements)
    assert resolution.problems == ()
    binding = Binding[Any, CellPair](
        claim_id="C01",
        revision="r1",
        domain=domain,
        claim_statement=statement,
        claim_conditions=conditions,
        measurements=measurements.measurements,
    )
    cases = [
        case
        for case in resolution.cases
        if keep is None or any(token in case.case_id for token in keep)
    ]
    decided = relation.fold(domain, [relation.observe(binding, case) for case in cases])
    refinement = relation.refine(domain, decided)
    positions = (
        [json.loads(witness.case_id) for witness in decided.outcome.witnesses]
        if isinstance(decided.outcome, Violated)
        else []
    )
    return decided.outcome.tag, None if refinement is None else refinement.label, positions


def _grid(ours: Sequence[float], base: Sequence[float], **extra: Row) -> list[Row]:
    rows: list[Row] = []
    for dataset, treatment, baseline in zip("ABC", ours, base, strict=True):
        rows.append((f"method=Ours,dataset={dataset}", treatment, 1.0, False))
        rows.append((f"method=Base,dataset={dataset}", baseline, 1.0, False))
    replaced = {row[0]: row for row in extra.values()}
    return [replaced.get(row[0], row) for row in rows]


def _consistency(**fields: Any) -> ConsistencyDomain:
    return ConsistencyDomain(
        metric="acc",
        treatment={"method": "Ours"},
        baseline={"method": "Base"},
        comparator=fields.pop("comparator", "gt"),
        over="dataset",
        in_scope=("A", "B", "C"),
        **fields,
    )


@pytest.mark.parametrize(
    ("domain", "rows", "expected"),
    [
        (_consistency(), _grid([80, 81, 82], [70, 71, 72]), ("holds", "holds", [])),
        (
            _consistency(),
            _grid([80, 70, 82], [70, 75, 72]),
            ("violated", "inconsistency", [[["dataset", "B"]]]),
        ),
        (
            _consistency(),
            _grid([80, 75, 82], [70, 0, 72], b=("method=Base,dataset=B", 74.6, 0.1, False)),
            ("inconclusive", "inconclusive", []),
        ),
        (
            _consistency(),
            _grid([80, 81, 82], [70, 0, 72], b=("method=Base,dataset=B", 71, 1.0, True)),
            ("inconclusive", "inconclusive", []),
        ),
        (_consistency(min_pass=2), _grid([80, 81, 60], [70, 71, 72]), ("holds", "holds", [])),
        (
            _consistency(min_pass=2),
            _grid([80, 71, 60], [70, 71, 72]),
            ("inconclusive", "inconclusive", []),
        ),
        (
            _consistency(min_pass=2),
            _grid([80, 61, 60], [70, 71, 72]),
            ("violated", "inconsistency", [[["dataset", "B"]], [["dataset", "C"]]]),
        ),
        (
            _consistency(comparator="ratio_ge", ratio=0.98),
            _grid([99, 99, 99], [100, 100, 100]),
            ("holds", "holds", []),
        ),
        (
            _consistency(comparator="ratio_ge", ratio=0.98),
            _grid([99, 90, 99], [100, 100, 100]),
            ("violated", "inconsistency", [[["dataset", "B"]]]),
        ),
        (
            _consistency(comparator="ratio_ge", ratio=0.98),
            _grid([99, 99, 99], [100, 0, 100]),
            ("inconclusive", "inconclusive", []),
        ),
    ],
    ids=[
        "holds",
        "hard-fail",
        "tie-within-gate",
        "approximate-side",
        "min-pass-holds",
        "min-pass-inconclusive",
        "min-pass-violated",
        "ratio-pass",
        "ratio-fail",
        "ratio-zero-reference",
    ],
)
def test_consistency_decisions(
    domain: ConsistencyDomain, rows: list[Row], expected: tuple[str, str, list[Any]]
) -> None:
    assert _decide(CONSISTENCY, domain, _cells(rows)) == expected


def _comparative_rows(a: float, b: float, widened: float) -> list[Row]:
    rows: list[Row] = []
    for dataset, subject in (("A", a), ("B", b), ("SVHN", widened)):
        rows.append((f"method=Ours,dataset={dataset}", subject, 1.0, False))
        rows.append((f"method=Base,dataset={dataset}", 70, 1.0, False))
    return rows


_COMPARATIVE = ComparativeDomain(
    metric="acc",
    subject={"method": "Ours"},
    reference={"method": "Base"},
    comparator="gt",
    over="dataset",
    in_scope=("A", "B"),
    widen=("SVHN",),
)
_UNIVERSAL = "Ours beats Base across all datasets."


@pytest.mark.parametrize(
    ("rows", "statement", "conditions", "expected"),
    [
        (
            _comparative_rows(80, 60, 80),
            _UNIVERSAL,
            None,
            ("violated", "scope_flip", [[["dataset", "B"]]]),
        ),
        (
            _comparative_rows(80, 80, 60),
            _UNIVERSAL,
            None,
            ("violated", "over_claim", [[["dataset", "SVHN"]]]),
        ),
        (
            _comparative_rows(80, 80, 60),
            "Ours beats Base on all datasets except SVHN.",
            None,
            ("holds", "documented_boundary", []),
        ),
        (
            _comparative_rows(80, 80, 60),
            "Ours beats Base on SVHN and the other datasets.",
            None,
            ("inconclusive", "inconclusive", []),
        ),
        (_comparative_rows(80, 80, 70), _UNIVERSAL, None, ("holds", "holds", [])),
        (
            _comparative_rows(80, 80, 60),
            _UNIVERSAL,
            "Every dataset except SVHN.",
            ("holds", "documented_boundary", []),
        ),
        (
            _comparative_rows(80, 80, 60),
            "Ours beats Base on all datasets except SVHN.",
            "Across all datasets.",
            ("violated", "over_claim", [[["dataset", "SVHN"]]]),
        ),
    ],
    ids=[
        "scope-flip",
        "undeclared-flip",
        "declared-flip",
        "ambiguous-flip",
        "widened-tie-holds",
        "conditions-declare",
        "conditions-override-statement",
    ],
)
def test_comparative_decisions(
    rows: list[Row], statement: str, conditions: str | None, expected: tuple[str, str, list[Any]]
) -> None:
    assert (
        _decide(COMPARATIVE, _COMPARATIVE, _cells(rows), statement=statement, conditions=conditions)
        == expected
    )


def _compound_rows(**changes: tuple[float, float, bool]) -> list[Row]:
    """Ours 80 against Base 70 in scope and 80 against 80 at ID, per backbone.

    `changes` maps `<backbone>_<dataset>` to `(ours, base, ours approximate)`.
    """

    rows: list[Row] = []
    for backbone in ("R18", "R50"):
        for dataset in ("O1", "O2", "ID"):
            default = (80.0, 80.0 if dataset == "ID" else 70.0, False)
            ours, base, approximate = changes.get(f"{backbone}_{dataset}", default)
            at = f"backbone={backbone},dataset={dataset}"
            rows.append((f"method=Ours,{at}", ours, 0.1, approximate))
            rows.append((f"method=Base,{at}", base, 0.1, False))
    return rows


_COMPOUND = CompoundConsistencyDomain(
    metric="acc",
    treatment={"method": "Ours"},
    baseline={"method": "Base"},
    group="backbone",
    groups=("R18", "R50"),
    comparator="gt",
    over="dataset",
    in_scope=("O1", "O2"),
    id_value="ID",
    id_comparator="ge",
    id_tolerance=0.5,
)


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (_compound_rows(), ("holds", "holds", [])),
        (
            _compound_rows(R50_O2=(60.0, 70.0, False)),
            ("violated", "inconsistency", [[["backbone", "R50"], ["dataset", "O2"]]]),
        ),
        (
            _compound_rows(R18_ID=(79.0, 80.0, False)),
            ("violated", "weakened", [[["backbone", "R18"], ["dataset", "ID"]]]),
        ),
        (_compound_rows(R18_ID=(79.6, 80.0, False)), ("holds", "holds", [])),
        (_compound_rows(R18_ID=(79.5, 80.0, False)), ("inconclusive", "inconclusive", [])),
        (_compound_rows(R18_ID=(85.0, 80.0, True)), ("inconclusive", "inconclusive", [])),
    ],
    ids=[
        "holds",
        "ood-fail",
        "id-drop-beyond",
        "id-drop-within",
        "id-drop-at-tolerance",
        "approximate-id",
    ],
)
def test_compound_consistency_decisions(
    rows: list[Row], expected: tuple[str, str, list[Any]]
) -> None:
    assert _decide(COMPOUND_CONSISTENCY, _COMPOUND, _cells(rows)) == expected


def _best_rows(group: str, **cells: tuple[float, bool]) -> list[Row]:
    """Ours 90 against B1 80 and B2 70 at A and B, with `cells` replacing `method_dataset`."""

    rows: list[Row] = []
    for dataset in ("A", "B"):
        for method, value in (("Ours", 90.0), ("B1", 80.0), ("B2", 70.0), ("Oracle", 99.0)):
            value, approximate = cells.get(f"{method}_{dataset}", (value, False))
            rows.append((f"method={method},dataset={dataset}{group}", value, 1.0, approximate))
    return rows


def _best(**fields: Any) -> BestBaselineConsistencyDomain:
    return BestBaselineConsistencyDomain(
        metric="acc",
        treatment={"method": "Ours"},
        baseline_axis="method",
        exclude=("Oracle",),
        comparator="gt",
        over="dataset",
        in_scope=("A", "B"),
        **fields,
    )


_GROUPED = {"group": "backbone", "groups": ("R18", "R50")}


@pytest.mark.parametrize(
    ("domain", "rows", "keep", "expected"),
    [
        (_best(), _best_rows(""), None, ("holds", "holds", [])),
        (
            _best(),
            _best_rows("", B1_B=(95.0, False), B2_B=(97.0, False)),
            None,
            ("violated", "inconsistency", [[["dataset", "B"], ["method", "B2"]]]),
        ),
        (
            _best(),
            _best_rows("", B2_A=(85.0, True)),
            None,
            ("inconclusive", "inconclusive", []),
        ),
        (
            _best(**_GROUPED),
            [*_best_rows(",backbone=R18"), *_best_rows(",backbone=R50")],
            ["R18"],
            ("inconclusive", "inconclusive", []),
        ),
        (
            _best(**_GROUPED, group_overrides={"R50": {"in_scope": ("A",)}}),
            [*_best_rows(",backbone=R18"), *_best_rows(",backbone=R50", B1_B=(95.0, False))],
            None,
            ("holds", "holds", []),
        ),
        (
            _best(**_GROUPED),
            [*_best_rows(",backbone=R18"), *_best_rows(",backbone=R50", B1_B=(95.0, False))],
            None,
            (
                "violated",
                "inconsistency",
                [[["backbone", "R50"], ["dataset", "B"], ["method", "B1"]]],
            ),
        ),
    ],
    ids=[
        "holds",
        "strongest-beating-baseline-decides",
        "approximate-weaker-baseline",
        "declared-group-without-cases",
        "group-override-scope",
        "grouped-failure",
    ],
)
def test_best_baseline_consistency_decisions(
    domain: BestBaselineConsistencyDomain,
    rows: list[Row],
    keep: list[str] | None,
    expected: tuple[str, str, list[Any]],
) -> None:
    assert _decide(BEST_BASELINE_CONSISTENCY, domain, _cells(rows), keep=keep) == expected


@pytest.mark.parametrize(
    ("subject", "reference", "comparator", "ratio", "expected"),
    [
        # The prints can be off by 0.5 + 0.05 together.
        ((80.0, 1.0), (79.4, 0.1), "gt", None, "pass"),
        ((80.0, 1.0), (79.5, 0.1), "gt", None, "inconclusive"),
        ((79.4, 0.1), (80.0, 1.0), "gt", None, "fail"),
        ((79.7, 0.1), (79.6, 0.1), "gt", None, "pass"),
        ((79.6, 0.1), (79.7, 0.1), "ge", None, "fail"),
        ((70.0, 0.1), (70.0, 0.1), "ge", None, "inconclusive"),
        ((71.0, 0.0), (70.0, 0.0), "gt", None, "inconclusive"),
        ((1e308, 1.0), (-1e308, 1.0), "gt", None, "inconclusive"),
        ((99.0, 1.0), (100.0, 1.0), "ratio_ge", 0.98, "pass"),
        ((97.0, 1.0), (100.0, 1.0), "ratio_ge", 0.98, "fail"),
        ((98.0, 1.0), (100.0, 1.0), "ratio_ge", 0.98, "inconclusive"),
        # 10 * 5.049 is 50.49, so the reference's rounding error counts ten times.
        ((50.5, 0.1), (5.0, 0.1), "ratio_ge", 10.0, "inconclusive"),
        ((50.6, 0.1), (5.0, 0.1), "ratio_ge", 10.0, "pass"),
        ((-1.0, 1.0), (100.0, 1.0), "ratio_le", 0.5, "inconclusive"),
        ((1.0, 1.0), (0.0, 1.0), "ratio_le", 0.5, "inconclusive"),
        ((1.0, 1.0), (-2.0, 1.0), "ratio_ge", 0.5, "inconclusive"),
        ((1.0, 1.0), (1e308, 1.0), "ratio_le", 1e10, "inconclusive"),
    ],
    ids=[
        "beyond-the-rounding-error",
        "within-the-rounding-error",
        "fail-beyond-the-rounding-error",
        "neighbouring-prints-pass",
        "neighbouring-prints-fail",
        "equal-values",
        "zero-precision",
        "overflowing-margin",
        "ratio-pass",
        "ratio-fail",
        "ratio-margin-zero",
        "ratio-scales-the-rounding-error",
        "ratio-beyond-the-scaled-error",
        "ratio-negative-subject",
        "ratio-zero-reference",
        "ratio-negative-reference",
        "ratio-overflowing-product",
    ],
)
def test_pair_outcome_boundaries(
    subject: tuple[float, float],
    reference: tuple[float, float],
    comparator: Any,
    ratio: float | None,
    expected: str,
) -> None:
    assert (
        pair_outcome(
            _measurement({}, subject[0], subject[1]),
            _measurement({}, reference[0], reference[1]),
            comparator,
            ratio,
        )
        == expected
    )


@pytest.mark.parametrize("approximate", [(True, False), (False, True)])
@pytest.mark.parametrize("comparator", ["gt", "ge", "lt", "le", "ratio_ge", "ratio_le"])
def test_an_approximate_measurement_is_never_asserted(
    approximate: tuple[bool, bool], comparator: Any
) -> None:
    subject = _measurement({}, 10.0, 0.001, approximate[0])
    reference = _measurement({}, 1.0, 0.001, approximate[1])
    ratio = 1.0 if comparator.startswith("ratio") else None
    assert pair_outcome(subject, reference, comparator, ratio) == "inconclusive"
    assert pair_outcome(reference, subject, comparator, ratio) == "inconclusive"


@pytest.mark.parametrize(
    ("subject", "reference", "comparator", "expected"),
    [
        # The tolerance is 0.5 and the prints can be off by 0.1 together.
        (79.6, 80.0, "ge", "pass"),
        (79.5, 80.0, "ge", "inconclusive"),
        (79.3, 80.0, "ge", "fail"),
        (79.4, 80.0, "gt", "fail"),
        (90.0, 80.0, "ge", "pass"),
        (80.4, 80.0, "le", "pass"),
        (80.5, 80.0, "le", "inconclusive"),
        (80.7, 80.0, "le", "fail"),
        (70.0, 80.0, "le", "pass"),
        (1e308, -1e308, "le", "inconclusive"),
    ],
    ids=[
        "ge-drop-within",
        "ge-drop-at-tolerance",
        "ge-drop-beyond",
        "gt-drop-beyond",
        "ge-improvement",
        "le-rise-within",
        "le-rise-at-tolerance",
        "le-rise-beyond",
        "le-drop",
        "overflowing-margin",
    ],
)
def test_id_check_boundaries(
    subject: float, reference: float, comparator: Any, expected: str
) -> None:
    assert (
        id_outcome(
            _measurement({}, subject, 0.1), _measurement({}, reference, 0.1), comparator, 0.5
        )
        == expected
    )


@pytest.mark.parametrize("comparator", ["gt", "ge", "lt", "le", "ratio_ge", "ratio_le"])
def test_a_percentage_is_not_compared_with_a_number_printed_without_the_sign(
    comparator: Comparator,
) -> None:
    percent = _measurement({}, 93.2, 0.1).model_copy(update={"percent": True})
    fraction = _measurement({}, 0.95, 0.01)
    ratio = 1.0 if comparator.startswith("ratio") else None
    assert pair_outcome(percent, fraction, comparator, ratio) == "inconclusive"
    assert pair_outcome(fraction, percent, comparator, ratio) == "inconclusive"
    assert pair_outcome(percent, percent.model_copy(update={"value": 80.0}), "gt", None) == "pass"
    assert id_outcome(percent, fraction, "ge", 0.5) == "inconclusive"


def test_the_id_check_without_a_tolerance_does_not_order_equal_prints() -> None:
    printed = _measurement({}, 69.4, 0.1)
    assert id_outcome(printed, printed, "ge", 0) == "inconclusive"
    assert id_outcome(_measurement({}, 69.5, 0.1), printed, "ge", 0) == "pass"
    assert id_outcome(_measurement({}, 69.3, 0.1), printed, "ge", 0) == "fail"


_TRUE_VALUES = st.decimals(min_value=0, max_value=200, places=5)
_PLACES = st.integers(min_value=0, max_value=3)
_ROUNDINGS = st.sampled_from([ROUND_HALF_UP, ROUND_HALF_EVEN, ROUND_HALF_DOWN])
_RATIOS = st.decimals(min_value="0.1", max_value=20, places=2)


def _printed(value: Decimal, places: int, rounding: str) -> Measurement:
    unit = Decimal(1).scaleb(-places)
    return _measurement({}, float(value.quantize(unit, rounding=rounding)), float(unit))


def _true(left: Decimal, right: Decimal, comparator: str) -> bool:
    return {"gt": left > right, "ge": left >= right, "lt": left < right, "le": left <= right}[
        comparator
    ]


@settings(max_examples=1000)
@given(data=st.data(), rounding=_ROUNDINGS, reference=_TRUE_VALUES)
def test_a_decided_pair_is_right_about_the_unrounded_values(
    data: st.DataObject, rounding: str, reference: Decimal
) -> None:
    """Whatever the values were before rounding, `pass` means true and `fail` means false."""

    comparator = data.draw(st.sampled_from(["gt", "ge", "lt", "le", "ratio_ge", "ratio_le"]))
    ratio = data.draw(_RATIOS) if comparator.startswith("ratio") else None
    target = reference if ratio is None else ratio * reference
    offset = data.draw(st.decimals(min_value=-2, max_value=2, places=5))
    subject = abs(target + offset)
    outcome = pair_outcome(
        _printed(subject, data.draw(_PLACES), rounding),
        _printed(reference, data.draw(_PLACES), rounding),
        cast(Comparator, comparator),
        None if ratio is None else float(ratio),
    )
    if outcome != "inconclusive":
        expected = _true(subject, target, comparator.removeprefix("ratio_"))
        assert (outcome == "pass") == expected


@settings(max_examples=1000)
@given(data=st.data(), rounding=_ROUNDINGS, reference=_TRUE_VALUES)
def test_a_decided_id_check_is_right_about_the_unrounded_values(
    data: st.DataObject, rounding: str, reference: Decimal
) -> None:
    comparator = data.draw(st.sampled_from(["gt", "ge", "lt", "le"]))
    tolerance = data.draw(st.sampled_from([Decimal(0), Decimal("0.5"), Decimal("0.05")]))
    subject = abs(reference + data.draw(st.decimals(min_value=-2, max_value=2, places=5)))
    outcome = id_outcome(
        _printed(subject, data.draw(_PLACES), rounding),
        _printed(reference, data.draw(_PLACES), rounding),
        cast(OrdinaryComparator, comparator),
        float(tolerance),
    )
    bound = -tolerance if comparator in ("gt", "ge") else tolerance
    if outcome != "inconclusive":
        assert (outcome == "pass") == _true(subject - reference, bound, comparator)
