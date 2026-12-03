"""One reported comparison's outcome, sound for every value that prints as the table shows.

A printed number stands for every true value that rounds to it, so it can be off by half
a unit of its last printed place. A comparison is decided only if it has the same answer
for all values that the two printed numbers stand for; otherwise it is `inconclusive`.
There is no global margin, and a reported spread is not read. An approximate measurement
is never asserted, a number printed with a percent sign is never compared with one printed
without it, and no overflow becomes a passing or failing comparison.

Why a decided pair is sound. Let `d` be the printed difference and `w` the sum of the two
half units. The true difference is at most `w` away from `d`, so `|d| > w` fixes its sign.
The case `|d| == w` with equal units is two neighbouring prints: rounding is monotone, so
the larger print has the larger true value. With different units that case does not occur
for decimal units, and it is `inconclusive` here in any event.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Literal, assert_never

from aratest.catalog.reported._domains import Comparator, OrdinaryComparator
from aratest.claims import Measurement

PairOutcome = Literal["pass", "fail", "inconclusive"]
"""What one compared pair says: the relation holds, fails, or cannot be asserted."""


def _ordered(left: Fraction, right: Fraction, comparator: OrdinaryComparator) -> bool:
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


def _half_unit(measurement: Measurement) -> Fraction | None:
    """Half the measurement's printed unit, or `None` when the unit is not positive."""

    unit = measurement.precision
    return Fraction(str(unit)) / 2 if math.isfinite(unit) and unit > 0 else None


def _decided(low: Fraction, high: Fraction, comparator: OrdinaryComparator) -> PairOutcome:
    """Compare with zero a difference that lies somewhere between `low` and `high`, both included."""

    at_low, at_high = (_ordered(bound, Fraction(0), comparator) for bound in (low, high))
    if at_low != at_high:
        return "inconclusive"
    return "pass" if at_low else "fail"


def pair_outcome(
    subject: Measurement,
    reference: Measurement,
    comparator: Comparator,
    ratio: float | None,
) -> PairOutcome:
    """Compare `subject` with `reference` (scaled by `ratio` for a ratio comparator).

    1. Either measurement approximate, or without a positive printed unit, or only one of
       them printed with a percent sign: `inconclusive`.
    2. An ordinary comparator compares the values. A ratio comparator compares the subject
       with `ratio * reference`; it requires a finite, nonnegative subject and a finite,
       strictly positive reference, and is otherwise `inconclusive`.
    3. The rounding error is half a printed unit of the subject plus half a printed unit of
       the reference, the latter multiplied by `ratio` for a ratio comparator.
    4. The comparator decides if it gives one answer for every difference within that error.
       Two different prints with the same unit are also decided, because rounding keeps order.
       Equal prints, a non-finite product or margin, and everything else are `inconclusive`.

    Raise `ValueError` for a ratio comparator without a ratio.
    """

    subject_error, reference_error = _half_unit(subject), _half_unit(reference)
    if subject.approximate or reference.approximate or subject.percent != reference.percent:
        return "inconclusive"
    if subject_error is None or reference_error is None:
        return "inconclusive"
    factor = Fraction(1)
    match comparator:
        case "gt" | "ge" | "lt" | "le":
            ordinary: OrdinaryComparator = comparator
        case "ratio_ge" | "ratio_le":
            if ratio is None:
                raise ValueError(f"the {comparator!r} comparator requires a ratio")
            if subject.value < 0 or reference.value <= 0:
                return "inconclusive"
            factor = Fraction(str(ratio))
            ordinary = "ge" if comparator == "ratio_ge" else "le"
        case _:
            assert_never(comparator)
    if not math.isfinite(subject.value - float(factor) * reference.value):
        return "inconclusive"
    printed = Fraction(str(subject.value)) - factor * Fraction(str(reference.value))
    if factor == 1 and subject_error == reference_error and abs(printed) >= 2 * subject_error:
        return "pass" if _ordered(printed, Fraction(0), ordinary) else "fail"
    error = subject_error + factor * reference_error
    return _decided(printed - error, printed + error, ordinary)


def id_outcome(
    subject: Measurement,
    reference: Measurement,
    comparator: OrdinaryComparator,
    tolerance: float,
) -> PairOutcome:
    """The one-sided ID check: fail only on a move in the degrading direction beyond `tolerance`.

    `margin = subject - reference`. For `ge`/`gt` the margin may fall to
    `-tolerance` (`ge` includes the boundary, `gt` does not); for `le`/`lt`
    it may rise to `+tolerance`. The check is decided if it has one answer for every
    margin within the rounding error of the two prints. An approximate measurement, one
    without a positive printed unit, a percent sign on only one of the two, or a non-finite
    margin is `inconclusive`. Without a
    tolerance this is `pair_outcome`, so equal prints are `inconclusive`.
    """

    if tolerance == 0:
        return pair_outcome(subject, reference, comparator, None)
    subject_error, reference_error = _half_unit(subject), _half_unit(reference)
    if subject.approximate or reference.approximate or subject.percent != reference.percent:
        return "inconclusive"
    if subject_error is None or reference_error is None:
        return "inconclusive"
    if not math.isfinite(subject.value - reference.value):
        return "inconclusive"
    allowed = Fraction(str(tolerance))
    bound = -allowed if comparator in ("ge", "gt") else allowed
    margin = Fraction(str(subject.value)) - Fraction(str(reference.value))
    error = subject_error + reference_error
    return _decided(margin - error - bound, margin + error - bound, comparator)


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
