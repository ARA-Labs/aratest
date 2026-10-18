"""Marks, the worst-outcome merge, and the threshold ladder the reported relations share.

A relation's monoid state holds marks: one per observed case, naming the
declared value it positions, its case ID, and its outcome. States combine
by set union, so combining is associative, commutative, and idempotent.
Counts come from distinct declared values, never from marks: observing the
same case twice cannot count twice. When several marks name one value, the
worst outcome wins (`fail`, then `inconclusive`, then `pass`); a declared
value with no mark is `inconclusive`, never a pass and never a violation.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Final, Literal

from pydantic import BaseModel

from aratest.catalog.reported._gate import PairOutcome
from aratest.claims import Refinement, Witness

ThresholdVerdict = Literal["holds", "inconclusive", "inconsistency"]
"""The refined verdict of the `consistency` threshold ladder."""

_SEVERITY: Final[Mapping[PairOutcome, int]] = {"pass": 0, "inconclusive": 1, "fail": 2}


class PairMark(BaseModel, frozen=True, extra="forbid"):
    """One observed pair at declared value `value`: its case, outcome, and compared values."""

    value: str
    case_id: str
    outcome: PairOutcome
    detail: str


def worst(outcomes: Iterable[PairOutcome]) -> PairOutcome | None:
    """The worst of `outcomes`, or `None` when there are none."""

    return max(outcomes, key=_SEVERITY.__getitem__, default=None)


def per_value(declared: Sequence[str], marks: Iterable[PairMark]) -> dict[str, PairOutcome]:
    """Each declared value's worst marked outcome; an unmarked value is `inconclusive`."""

    by_value: dict[str, list[PairOutcome]] = {}
    for mark in marks:
        by_value.setdefault(mark.value, []).append(mark.outcome)
    return {value: worst(by_value.get(value, ())) or "inconclusive" for value in declared}


def threshold(outcomes: Mapping[str, PairOutcome], min_pass: int | None) -> ThresholdVerdict:
    """The `consistency` ladder over per-value outcomes.

    Without `min_pass`: any fail is an inconsistency, then any inconclusive
    value is inconclusive, else it holds. With `min_pass = k`: at least `k`
    passes hold; passes plus inconclusive values reaching `k` are
    inconclusive (the shortfall may be noise); otherwise it is an
    inconsistency.
    """

    passes = sum(outcome == "pass" for outcome in outcomes.values())
    unsure = sum(outcome == "inconclusive" for outcome in outcomes.values())
    if min_pass is not None:
        if passes >= min_pass:
            return "holds"
        if passes + unsure >= min_pass:
            return "inconclusive"
        return "inconsistency"
    if any(outcome == "fail" for outcome in outcomes.values()):
        return "inconsistency"
    if unsure:
        return "inconclusive"
    return "holds"


def values_with(outcomes: Mapping[str, PairOutcome], outcome: PairOutcome) -> list[str]:
    """The sorted declared values whose outcome is `outcome`."""

    return sorted(value for value, found in outcomes.items() if found == outcome)


def witnesses(pairs: Iterable[tuple[str, str]]) -> tuple[Witness, ...]:
    """`(case_id, detail)` pairs as witnesses, sorted by case ID, each case once."""

    chosen: dict[str, str] = {}
    for case_id, detail in sorted(pairs):
        chosen.setdefault(case_id, detail)
    return tuple(Witness(case_id=case_id, detail=detail) for case_id, detail in chosen.items())


def failing_witnesses(marks: Iterable[PairMark]) -> tuple[Witness, ...]:
    """Every failing mark as a witness."""

    return witnesses((mark.case_id, mark.detail) for mark in marks if mark.outcome == "fail")


def phrase(axis: str, values: Iterable[str]) -> str:
    """`axis in [a, b]` with the values sorted."""

    return f"{axis} in [{', '.join(sorted(values))}]"


def refinement_of(basis: str) -> Refinement | None:
    """The refinement that names a decision's refined verdict, its basis."""

    return Refinement(label=basis) if basis else None
