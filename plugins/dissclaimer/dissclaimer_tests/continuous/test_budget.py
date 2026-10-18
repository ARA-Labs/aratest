"""Budget admission and settlement on ledgers folded from real journal events.

Runs are admitted only when `admission` says `start`, as the service does,
and settled with what `charge` decides from the evidence an agent left.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final

import pytest
from dissclaimer.agents.openhands import UsageRecord
from dissclaimer.continuous._budget import admission, charge
from dissclaimer.continuous._journal import ContinuousState
from dissclaimer.continuous._models import BindingKey as Key
from dissclaimer.continuous._models import (
    CampaignLimits,
    RunEnded,
    RunScheduled,
    RunStarted,
    ServiceStarted,
    SessionSettings,
    run_id_of,
)
from hypothesis import given
from hypothesis import strategies as st

_T0: Final = datetime(2026, 10, 1, 23, tzinfo=UTC)
_DAY: Final = date(2026, 10, 1)
_KEYS: Final = tuple(
    Key(
        claim_id=f"C{i}", family_id="seed_resampling", family_version="1", params_digest=f"{i:064x}"
    )
    for i in range(6)
)
_CENTS: Final = st.integers(min_value=1, max_value=500).map(lambda cents: Decimal(cents) / 100)


def _state() -> ContinuousState:
    state = ContinuousState()
    state.apply(
        ServiceStarted(
            seq=0, at=_T0, settings=SessionSettings(limits=CampaignLimits(max_runs=99)), pid=1
        )
    )
    return state


def _admit(state: ContinuousState, key: Key, run_usd: Decimal, day: date) -> str:
    seq = state.next_seq
    run_id = run_id_of(seq)
    history = state.bindings.get(key)
    state.apply(
        RunScheduled(
            seq=seq,
            at=_T0,
            run_id=run_id,
            binding_key=key,
            attempt=1 if history is None else history.scheduled + 1,
            reserved_usd=run_usd,
            admission_day=day,
        )
    )
    state.apply(RunStarted(seq=state.next_seq, at=_T0, run_id=run_id, pid=2))
    return run_id


def _settle(state: ContinuousState, run_id: str, charged: Decimal) -> None:
    state.apply(
        RunEnded(
            seq=state.next_seq,
            at=_T0,
            run_id=run_id,
            status="complete",
            report_status="complete",
            reason_code=None,
            detail="",
            charged_usd=charged,
            charge_basis="measured",
            seconds=1.0,
        )
    )


@given(
    run_usd=_CENTS,
    budget_runs=st.integers(min_value=1, max_value=6),
    daily_runs=st.integers(min_value=1, max_value=6),
    steps=st.lists(
        st.tuples(st.booleans(), st.integers(min_value=0, max_value=5), st.floats(0, 1)),
        max_size=30,
    ),
)
def test_concurrent_reservations_never_admit_past_the_budget_or_the_daily_cap(
    run_usd: Decimal,
    budget_runs: int,
    daily_runs: int,
    steps: list[tuple[bool, int, float]],
) -> None:
    limits = CampaignLimits(budget_usd=run_usd * budget_runs, daily_usd=run_usd * daily_runs)
    state = _state()
    for admit, index, fraction in steps:
        in_flight = state.runs_in("started")
        if admit:
            key = _KEYS[index]
            if admission(state, limits, run_usd, _DAY) == "start" and not state.busy(key):
                _admit(state, key, run_usd, _DAY)
        elif in_flight:
            run = in_flight[index % len(in_flight)]
            _settle(
                state,
                run.run_id,
                (run.reserved_usd * Decimal(str(fraction))).quantize(Decimal("0.01")),
            )
        committed = state.charged_total + state.outstanding_usd
        assert limits.budget_usd is not None and limits.daily_usd is not None
        assert committed <= limits.budget_usd
        assert state.charged_on(_DAY) + state.outstanding_usd <= limits.daily_usd


def test_a_reservation_held_across_midnight_counts_against_the_new_day() -> None:
    run_usd = Decimal("2")
    limits = CampaignLimits(daily_usd=Decimal("3"))
    state = _state()
    run_id = _admit(state, _KEYS[0], run_usd, _DAY)
    tomorrow = _DAY + timedelta(days=1)

    assert admission(state, limits, run_usd, tomorrow) == "wait_for_settlement"
    _settle(state, run_id, Decimal("2"))
    assert admission(state, limits, run_usd, tomorrow) == "start"
    assert admission(state, limits, run_usd, _DAY) == "wait_for_next_day"


@given(run_usd=_CENTS, over=_CENTS)
def test_a_measured_overspend_is_charged_in_full_and_stops_further_admission(
    run_usd: Decimal, over: Decimal
) -> None:
    measured = UsageRecord(
        accounting="measured",
        cost_usd=float(run_usd + over),
        max_cost_usd=float(run_usd),
        overshoot_usd=float(over),
        tokens=10,
        wall_seconds=1.0,
        stop="cost_exhausted",
    )
    charged, basis = charge(
        trusted=True, run_usd=run_usd, usage=measured, usage_invalid=False, workspace_present=True
    )
    assert (charged, basis) == (Decimal(str(float(run_usd + over))), "measured")
    assert charged > run_usd

    limits = CampaignLimits(budget_usd=run_usd * 2)
    state = _state()
    _settle(state, _admit(state, _KEYS[0], run_usd, _DAY), charged)
    assert state.charged_total == charged
    expected = "stop_budget" if charged + run_usd > run_usd * 2 else "start"
    assert admission(state, limits, run_usd, _DAY) == expected


_UNKNOWN: Final = UsageRecord(
    accounting="unknown",
    cost_usd=None,
    max_cost_usd=1.0,
    overshoot_usd=None,
    tokens=None,
    wall_seconds=1.0,
    stop="accounting_failed",
)
_OTHER_LIMIT: Final = UsageRecord(
    accounting="measured",
    cost_usd=0.25,
    max_cost_usd=2.0,
    overshoot_usd=0.0,
    tokens=10,
    wall_seconds=1.0,
    stop="finished",
)


@pytest.mark.parametrize(
    ("trusted", "usage", "invalid", "workspace", "basis"),
    [
        (True, _UNKNOWN, False, True, "estimated_accounting_unknown"),
        (True, None, True, True, "estimated_accounting_unknown"),
        (True, None, False, True, "estimated_accounting_unknown"),
        (True, _OTHER_LIMIT, False, True, "estimated_accounting_unknown"),
        (False, _OTHER_LIMIT, False, True, "estimated_untrusted_agent"),
        (False, None, False, False, "estimated_untrusted_agent"),
    ],
    ids=[
        "unknown-accounting",
        "invalid-usage",
        "missing-usage-after-workspace",
        "another-limit",
        "untrusted-measured",
        "untrusted-nothing",
    ],
)
def test_unknown_or_untrusted_usage_is_charged_the_whole_reservation(
    trusted: bool,
    usage: UsageRecord | None,
    invalid: bool,
    workspace: bool,
    basis: str,
) -> None:
    assert charge(
        trusted=trusted,
        run_usd=Decimal(1),
        usage=usage,
        usage_invalid=invalid,
        workspace_present=workspace,
    ) == (Decimal(1), basis)


@given(run_usd=_CENTS, tokens=st.integers(min_value=0, max_value=10**9))
def test_a_trusted_subscription_run_is_charged_nothing_and_never_blocks_admission(
    run_usd: Decimal, tokens: int
) -> None:
    subscription = UsageRecord(
        accounting="subscription",
        cost_usd=None,
        max_cost_usd=float(run_usd),
        overshoot_usd=None,
        tokens=tokens,
        wall_seconds=1.0,
        stop="finished",
    )
    assert charge(
        trusted=True,
        run_usd=run_usd,
        usage=subscription,
        usage_invalid=False,
        workspace_present=True,
    ) == (Decimal(0), "subscription")
    assert charge(
        trusted=False,
        run_usd=run_usd,
        usage=subscription,
        usage_invalid=False,
        workspace_present=True,
    ) == (run_usd, "estimated_untrusted_agent")

    limits = CampaignLimits(budget_usd=run_usd, daily_usd=run_usd)
    state = _state()
    for key in _KEYS:
        assert admission(state, limits, run_usd, _DAY) == "start"
        _settle(state, _admit(state, key, run_usd, _DAY), Decimal(0))
    assert state.charged_total == 0


def test_a_trusted_run_that_never_started_a_workspace_costs_nothing() -> None:
    assert charge(
        trusted=True, run_usd=Decimal(1), usage=None, usage_invalid=False, workspace_present=False
    ) == (Decimal(0), "not_started")
