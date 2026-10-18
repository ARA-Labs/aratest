"""The two-sided Clopper-Pearson interval for a binomial proportion, in pure Python.

With `alpha = 1 - confidence`, the lower bound for `count` successes in `n`
trials solves `P(X >= count | n, p) = alpha / 2` and the upper bound solves
`P(X <= count | n, p) = alpha / 2`. "Exact" names the statistical
construction: the endpoints themselves are floating-point approximations.

Each tail is a sum of binomial terms evaluated in log space, from exact
binomial coefficients, and summed with a stable log-sum-exp. Neither tail is
computed as one minus the other. Each equation is monotone in `p` and is
solved by bisection that keeps both bracketing endpoints until they are
`1e-15` apart or adjacent floats; the outer endpoint of the bracket is
returned, so the interval is never narrowed by rounding a midpoint. At
`count == 0` and `count == n` the bounds have closed forms, with outer bounds
0 and 1.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Final

_WIDTH: Final[float] = 1e-15
"""The bracket width at which bisection stops."""


class IntervalNumericalError(ArithmeticError):
    """The interval's arithmetic produced a non-finite value or an inconsistent bracket."""


def _log_coefficients(n: int, start: int, stop: int) -> list[float]:
    """`log C(n, i)` for `i` from `start` to `stop`, from exact integer coefficients."""

    coefficient = math.comb(n, start)
    logs: list[float] = []
    for i in range(start, stop + 1):
        logs.append(math.log(coefficient))
        coefficient = coefficient * (n - i) // (i + 1)
    return logs


def _log_tail(n: int, start: int, logs: list[float]) -> Callable[[float], float]:
    """`p -> log sum_{i=start}^{start+len(logs)-1} C(n, i) p^i (1-p)^(n-i)`, stably."""

    def log_tail(p: float) -> float:
        log_p = math.log(p)
        log_q = math.log1p(-p)
        terms = [
            log_coefficient + i * log_p + (n - i) * log_q
            for i, log_coefficient in enumerate(logs, start)
        ]
        largest = max(terms)
        if not math.isfinite(largest):
            raise IntervalNumericalError(f"a binomial term is {largest} at p={p!r}")
        return largest + math.log(math.fsum(math.exp(term - largest) for term in terms))

    return log_tail


def _bisect(
    function: Callable[[float], float], target: float, *, increasing: bool
) -> tuple[float, float]:
    """The bracket `(low, high)` in `[0, 1]` around the root of `function(p) = target`."""

    low, high = 0.0, 1.0
    while high - low > _WIDTH:
        middle = low + (high - low) / 2
        if not low < middle < high:
            break
        value = function(middle)
        if not math.isfinite(value):
            raise IntervalNumericalError(f"the tail is {value} at p={middle!r}")
        if (value < target) == increasing:
            low = middle
        else:
            high = middle
    return low, high


def clopper_pearson(count: int, n: int, confidence: float) -> tuple[float, float]:
    """The two-sided Clopper-Pearson interval `(lower, upper)` for `count` successes in `n` trials.

    Raise `ValueError` when `n <= 0`, `count` is outside `[0, n]`, or
    `confidence` is not in `(0, 1)`, and `IntervalNumericalError` when the
    arithmetic does not give finite, ordered endpoints.
    """

    if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
        raise ValueError(f"the number of trials must be a positive integer, not {n!r}")
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= n:
        raise ValueError(f"the count must be an integer in [0, {n}], not {count!r}")
    if not (math.isfinite(confidence) and 0 < confidence < 1):
        raise ValueError(f"the confidence must lie in (0, 1), not {confidence!r}")
    log_target = math.log((1 - confidence) / 2)
    if not math.isfinite(log_target):
        raise IntervalNumericalError(f"alpha / 2 underflows at confidence {confidence!r}")

    if count == 0:
        lower = 0.0
    elif count == n:
        lower = math.exp(log_target / n)
    else:
        upper_tail = _log_tail(n, count, _log_coefficients(n, count, n))
        lower, _ = _bisect(upper_tail, log_target, increasing=True)

    if count == n:
        upper = 1.0
    elif count == 0:
        upper = -math.expm1(log_target / n)
    else:
        lower_tail = _log_tail(n, 0, _log_coefficients(n, 0, count))
        _, upper = _bisect(lower_tail, log_target, increasing=False)

    if not (math.isfinite(lower) and math.isfinite(upper) and 0 <= lower <= upper <= 1):
        raise IntervalNumericalError(
            f"the interval for {count} of {n} at confidence {confidence!r} is "
            f"[{lower!r}, {upper!r}]"
        )
    return lower, upper
