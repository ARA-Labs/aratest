"""The pair gate: one reported comparison's outcome, from printed precision alone.

An approximate measurement is never asserted. The noise gate of a pair is
half the coarser printed quantum of its two measurements, as the adopted
`resolution` policy defines it; there is no global margin, and a reported
spread is not read. Any non-finite intermediate value, and a gate that is
not a positive finite number, give `inconclusive`: no overflow becomes a
passing or failing comparison.
"""

from __future__ import annotations

import math
from typing import Literal, assert_never

from aratest.catalog.reported._domains import Comparator, OrdinaryComparator
from aratest.claims import Measurement

PairOutcome = Literal["pass", "fail", "inconclusive"]
"""What one compared pair says: the relation holds, fails, or cannot be asserted."""


def _ordered(left: float, right: float, comparator: OrdinaryComparator) -> bool:
    match comparator:
        case "gt":
            return left > right
        case "ge":
            return left >= right
        case "lt":
            return left < right
        case "le":
            return left <= right
        case _:
            assert_never(comparator)


def noise_gate(subject: Measurement, reference: Measurement) -> float | None:
    """Half the coarser printed quantum of the pair, or `None` when it is not positive and finite."""

    gate = max(subject.precision, reference.precision) / 2
    return gate if math.isfinite(gate) and gate > 0 else None


def pair_outcome(
    subject: Measurement,
    reference: Measurement,
    comparator: Comparator,
    ratio: float | None,
) -> PairOutcome:
    """Compare `subject` with `reference` (scaled by `ratio` for a ratio comparator).

    1. Either measurement approximate: `inconclusive`.
    2. The gate is `noise_gate`; without one, `inconclusive`.
    3. An ordinary comparator compares the values. A ratio comparator
       compares the subject with `ratio * reference`; it requires a finite,
       nonnegative subject and a finite, strictly positive reference, and is
       otherwise `inconclusive`. The gate is absolute and unscaled.
    4. A non-finite product or margin, or `|margin| < gate`, is
       `inconclusive`; otherwise the comparator decides.

    Raise `ValueError` for a ratio comparator without a ratio.
    """

    if subject.approximate or reference.approximate:
        return "inconclusive"
    gate = noise_gate(subject, reference)
    if gate is None:
        return "inconclusive"
    match comparator:
        case "gt" | "ge" | "lt" | "le":
            target = reference.value
            ordinary: OrdinaryComparator = comparator
        case "ratio_ge" | "ratio_le":
            if ratio is None:
                raise ValueError(f"the {comparator!r} comparator requires a ratio")
            if subject.value < 0 or reference.value <= 0:
                return "inconclusive"
            target = ratio * reference.value
            ordinary = "ge" if comparator == "ratio_ge" else "le"
        case _:
            assert_never(comparator)
    margin = subject.value - target
    if not (math.isfinite(target) and math.isfinite(margin)) or abs(margin) < gate:
        return "inconclusive"
    return "pass" if _ordered(subject.value, target, ordinary) else "fail"


def id_outcome(
    subject: Measurement,
    reference: Measurement,
    comparator: OrdinaryComparator,
    tolerance: float,
) -> PairOutcome:
    """The one-sided ID check: fail only on a move in the degrading direction beyond `tolerance`.

    `margin = subject - reference`. For `ge`/`gt` the margin may fall to
    `-tolerance` (`ge` includes the boundary, `gt` does not); for `le`/`lt`
    it may rise to `+tolerance`. There is no noise gate. An approximate
    measurement or a non-finite margin is `inconclusive`.
    """

    if subject.approximate or reference.approximate:
        return "inconclusive"
    margin = subject.value - reference.value
    if not math.isfinite(margin):
        return "inconclusive"
    bound = -tolerance if comparator in ("ge", "gt") else tolerance
    return "pass" if _ordered(margin, bound, comparator) else "fail"


def comparison_detail(
    subject: Measurement, reference: Measurement, comparator: Comparator, ratio: float | None
) -> str:
    """The compared values as a witness detail, such as `71.2 gt 72.0` or `71.2 ratio_ge 0.98 * 72.0`."""

    if ratio is None:
        return f"{subject.value!r} {comparator} {reference.value!r}"
    return f"{subject.value!r} {comparator} {ratio!r} * {reference.value!r}"


def id_detail(
    subject: Measurement, reference: Measurement, comparator: OrdinaryComparator, tolerance: float
) -> str:
    """The compared ID values and tolerance as a witness detail."""

    return f"{subject.value!r} {comparator} {reference.value!r} within {tolerance!r}"
