"""The budget policy and the usage record, on explicit observations.

The policy is pure: each test hands it observed costs, observation times,
elapsed time, and limits, and checks the decision.
"""

from __future__ import annotations

import math
from typing import Final

import pytest
from dissclaimer.agents.openhands import BudgetConfig, CostObservation, decide, usage_record
from hypothesis import assume, given
from hypothesis import strategies as st

_LIMITS: Final = BudgetConfig(
    max_cost_usd=2.0, max_wall_seconds=600.0, max_accounting_staleness_seconds=30.0
)
_COSTS: Final = st.floats(min_value=0.0, max_value=1e6, allow_nan=False, allow_infinity=False)


def _seen(cost: float | None, *, at: float = 100.0, tokens: int | None = 10) -> CostObservation:
    return CostObservation(cost_usd=cost, tokens=tokens, observed_at=at)


@given(cost=_COSTS, elapsed=st.floats(min_value=0.0, max_value=599.0))
def test_a_fresh_trusted_cost_stops_exactly_when_it_reaches_the_limit(
    cost: float, elapsed: float
) -> None:
    assume(cost > 0)
    decision = decide(
        _LIMITS,
        now=elapsed,
        started_at=0.0,
        latest=_seen(cost, at=elapsed),
        previous=_seen(0.0, at=0.0, tokens=0),
        cancel_requested=False,
    )

    assert decision.accounting == "measured"
    assert _LIMITS.max_cost_usd is not None
    assert decision.stop == (cost >= _LIMITS.max_cost_usd)
    if decision.stop:
        assert decision.cause == "cost_exhausted"


@pytest.mark.parametrize(
    ("latest", "previous"),
    [
        (_seen(None), None),
        (_seen(math.nan), None),
        (_seen(math.inf), None),
        (_seen(-0.01), None),
        (_seen(0.5), _seen(0.75, at=90.0)),
        (_seen(0.5, tokens=5), _seen(0.5, at=90.0, tokens=6)),
        (_seen(0.0, tokens=1200), None),
        (_seen(0.5, tokens=None), _seen(0.75, at=90.0, tokens=None)),
        (_seen(0.0, tokens=None), None),
    ],
    ids=[
        "unknown",
        "nan",
        "infinite",
        "negative",
        "decreasing",
        "fewer-tokens",
        "unpriced",
        "decreasing-with-unknown-tokens",
        "zero-cost-with-unknown-tokens",
    ],
)
def test_untrusted_accounting_stops_the_run_as_unresolved(
    latest: CostObservation, previous: CostObservation | None
) -> None:
    decision = decide(
        _LIMITS, now=100.0, started_at=0.0, latest=latest, previous=previous, cancel_requested=False
    )

    assert (decision.cause, decision.accounting) == ("accounting_failed", "unresolved")


@given(staleness=st.floats(min_value=30.001, max_value=1e4), observed=st.booleans())
def test_accounting_older_than_the_staleness_limit_stops_the_run(
    staleness: float, observed: bool
) -> None:
    latest = _seen(0.1, at=50.0) if observed else None
    decision = decide(
        _LIMITS,
        now=50.0 + staleness,
        started_at=50.0,
        latest=latest,
        previous=None,
        cancel_requested=False,
    )

    assert (decision.cause, decision.accounting) == ("accounting_failed", "unresolved")


def test_cancellation_stops_a_run_whose_accounting_is_sound() -> None:
    decision = decide(
        _LIMITS,
        now=10.0,
        started_at=0.0,
        latest=_seen(0.1, at=9.0),
        previous=None,
        cancel_requested=True,
    )

    assert (decision.cause, decision.accounting) == ("cancelled", "measured")


@given(elapsed=st.floats(min_value=0.0, max_value=1e5))
def test_wall_time_stops_the_run_at_its_limit(elapsed: float) -> None:
    decision = decide(
        _LIMITS,
        now=elapsed,
        started_at=0.0,
        latest=_seen(0.1, at=elapsed),
        previous=None,
        cancel_requested=False,
    )

    assert decision.stop == (elapsed >= _LIMITS.max_wall_seconds)


@given(
    cost=_COSTS,
    limit=st.floats(min_value=0.01, max_value=1e3),
    tokens=st.none() | st.integers(min_value=0, max_value=10**9),
)
def test_usage_keeps_the_measured_cost_and_its_overshoot_unclamped(
    cost: float, limit: float, tokens: int | None
) -> None:
    usage = usage_record(
        cost_usd=cost,
        tokens=tokens,
        max_cost_usd=limit,
        wall_seconds=1.0,
        stop="cost_exhausted",
        accounting_trusted=True,
    )

    assert usage.accounting == "measured"
    assert usage.cost_usd == cost
    assert usage.tokens == tokens
    assert usage.overshoot_usd == max(0.0, cost - limit)


@pytest.mark.parametrize(
    ("cost", "trusted"),
    [(1.0, False), (None, True), (math.nan, True), (-1.0, True)],
)
def test_usage_without_trusted_accounting_is_unknown_never_zero(
    cost: float | None, trusted: bool
) -> None:
    usage = usage_record(
        cost_usd=cost,
        tokens=None,
        max_cost_usd=1.0,
        wall_seconds=1.0,
        stop="accounting_failed",
        accounting_trusted=trusted,
    )

    assert (usage.accounting, usage.cost_usd, usage.overshoot_usd) == ("unknown", None, None)


@pytest.mark.parametrize(
    ("latest", "previous", "cause"),
    [
        (_seen(0.5, tokens=None), _seen(0.25, at=90.0, tokens=10), None),
        (_seen(0.5, tokens=10), _seen(0.25, at=90.0, tokens=None), None),
        (_seen(2.0, tokens=None), None, "cost_exhausted"),
    ],
    ids=["latest-unknown", "previous-unknown", "cost-cap-reached"],
)
def test_unknown_tokens_leave_a_measured_cost_in_charge(
    latest: CostObservation, previous: CostObservation | None, cause: str | None
) -> None:
    decision = decide(
        _LIMITS, now=100.0, started_at=0.0, latest=latest, previous=previous, cancel_requested=False
    )

    assert (decision.cause, decision.accounting) == (cause, "measured")


@pytest.mark.parametrize("native_cost", [None, 0.0, 4.0])
def test_subscription_usage_is_not_blocked_by_unavailable_or_estimated_prices(
    native_cost: float | None,
) -> None:
    decision = decide(
        _LIMITS,
        now=100.0,
        started_at=0.0,
        latest=_seen(native_cost, at=100.0, tokens=1200),
        previous=_seen(None, at=99.0, tokens=1000),
        cancel_requested=False,
        billing_mode="subscription",
    )

    assert decision.cause is None
    assert decision.accounting == "subscription"


@pytest.mark.parametrize(
    ("latest", "previous"),
    [
        (_seen(None, tokens=None), None),
        (_seen(None, at=60.0, tokens=1200), None),
        (_seen(None, tokens=1000), _seen(None, at=99.0, tokens=1200)),
        (_seen(None, at=math.nan, tokens=1200), None),
        (_seen(None, at=math.inf, tokens=1200), None),
        (_seen(None, at=101.0, tokens=1200), None),
    ],
    ids=[
        "missing",
        "stale",
        "decreasing",
        "clock-nan",
        "clock-infinite",
        "clock-in-the-future",
    ],
)
def test_subscription_usage_refuses_missing_stale_decreasing_or_misclocked_tokens(
    latest: CostObservation,
    previous: CostObservation | None,
) -> None:
    decision = decide(
        _LIMITS,
        now=100.0,
        started_at=0.0,
        latest=latest,
        previous=previous,
        cancel_requested=False,
        billing_mode="subscription",
    )

    assert (decision.cause, decision.accounting) == ("accounting_failed", "unresolved")


@pytest.mark.parametrize("native_cost", [None, 0.0, 4.0])
def test_subscription_receipts_keep_tokens_without_fabricating_a_dollar_bill(
    native_cost: float | None,
) -> None:
    usage = usage_record(
        cost_usd=native_cost,
        tokens=1200,
        max_cost_usd=None,
        wall_seconds=1.0,
        stop="finished",
        accounting_trusted=True,
        billing_mode="subscription",
    )
    restored = type(usage).model_validate_json(usage.model_dump_json())
    assert restored.accounting == "subscription"
    assert restored.tokens == 1200
    assert restored.cost_usd is None
    assert restored.overshoot_usd is None
    assert restored.native_cost_estimate_usd == native_cost


@pytest.mark.parametrize("trusted", [True, False])
def test_subscription_missing_final_tokens_cannot_be_settled(trusted: bool) -> None:
    usage = usage_record(
        cost_usd=4.0,
        tokens=None,
        max_cost_usd=None,
        wall_seconds=1.0,
        stop="finished",
        accounting_trusted=trusted,
        billing_mode="subscription",
    )
    assert usage.accounting == "unknown"
    assert usage.cost_usd is None
    assert usage.overshoot_usd is None
    assert usage.native_cost_estimate_usd == 4.0


@pytest.mark.parametrize(
    ("elapsed", "cancelled", "cause"),
    [(100.0, True, "cancelled"), (600.0, False, "wall_timeout")],
)
def test_subscription_still_obeys_cancellation_and_wall_limits(
    elapsed: float,
    cancelled: bool,
    cause: str,
) -> None:
    decision = decide(
        BudgetConfig(max_wall_seconds=600.0),
        now=elapsed,
        started_at=0.0,
        latest=_seen(None, at=elapsed, tokens=1200),
        previous=_seen(None, at=elapsed - 1.0, tokens=1000),
        cancel_requested=cancelled,
        billing_mode="subscription",
    )
    assert decision.cause == cause
    assert decision.accounting == "subscription"


def test_metered_budget_without_a_genuine_dollar_limit_is_refused() -> None:
    with pytest.raises(ValueError):
        decide(
            BudgetConfig(),
            now=100.0,
            started_at=0.0,
            latest=_seen(0.5),
            previous=None,
            cancel_requested=False,
        )
