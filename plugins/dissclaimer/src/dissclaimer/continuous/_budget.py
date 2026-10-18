"""Budget admission and run settlement.

Both functions are pure. `admission` decides from the ledger of a folded
journal whether one more run may start now; `charge` decides what an ended
run costs from the evidence its agent left. The local ledger controls only
admission: it cannot enforce a provider's spending limit, so a measured
overspend is charged in full and never clamped.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from dissclaimer.agents.openhands import UsageRecord
from dissclaimer.continuous._journal import ContinuousState
from dissclaimer.continuous._models import CampaignLimits, ChargeBasis

Admission = Literal["start", "wait_for_settlement", "wait_for_next_day", "stop_budget"]
"""Whether one more run may start: now, after reservations settle, tomorrow, or never."""


def admission(
    state: ContinuousState, limits: CampaignLimits, run_usd: Decimal, today: date
) -> Admission:
    """Whether a run reserving `run_usd` may be admitted on UTC `today`.

    With `charged` the settled total, `outstanding` every held reservation,
    and `charged_today` the settled charges of runs admitted today:

    1. `stop_budget` when `charged + run_usd` exceeds the total budget:
       charges only grow, so waiting cannot help;
    2. `wait_for_next_day` when `charged_today + run_usd` exceeds the
       daily cap;
    3. `wait_for_settlement` when adding the outstanding reservations would
       exceed either limit;
    4. `start` otherwise.

    Outstanding reservations count against every day until they settle, so
    a run that crosses midnight frees nothing it may still spend.
    """

    charged = state.charged_total
    charged_today = state.charged_on(today)
    outstanding = state.outstanding_usd
    budget, daily = limits.budget_usd, limits.daily_usd
    if budget is not None and charged + run_usd > budget:
        return "stop_budget"
    if daily is not None and charged_today + run_usd > daily:
        return "wait_for_next_day"
    if budget is not None and charged + outstanding + run_usd > budget:
        return "wait_for_settlement"
    if daily is not None and charged_today + outstanding + run_usd > daily:
        return "wait_for_settlement"
    return "start"


def usd(value: float) -> Decimal:
    """A float cost as the `Decimal` its shortest representation names."""

    return Decimal(str(value))


def charge(
    *,
    trusted: bool,
    run_usd: Decimal,
    usage: UsageRecord | None,
    usage_invalid: bool,
    workspace_present: bool,
) -> tuple[Decimal, ChargeBasis]:
    """What an ended run is charged, and on what basis.

    - An agent without a trusted usage contract is charged its reservation.
    - A trusted agent that left no usage and no workspace record never
      started a container, so no model was called: it is charged nothing.
    - A trusted, valid, measured usage whose limit is this run's `run_usd`
      is charged as measured, even above the reservation.
    - A trusted, valid subscription usage (known tokens on a credential pinned
      to the operator's subscription endpoint) has no per-run bill: it is
      charged nothing.
    - Anything else (unknown accounting, a missing or invalid usage after a
      workspace record exists, another limit) is charged the reservation.

    Nothing the agent's model wrote can lower a charge: only host-written
    `usage.json` is read, and only from the trusted agent.
    """

    if not trusted:
        return run_usd, "estimated_untrusted_agent"
    if usage is None and not usage_invalid and not workspace_present:
        return Decimal(0), "not_started"
    if usage is not None and usage.accounting == "subscription":
        return Decimal(0), "subscription"
    if (
        usage is not None
        and usage.accounting == "measured"
        and usage.cost_usd is not None
        and usage.max_cost_usd is not None
    ):
        try:
            limit_matches = usd(usage.max_cost_usd) == run_usd
            cost = usd(usage.cost_usd)
        except InvalidOperation:
            return run_usd, "estimated_accounting_unknown"
        if limit_matches and cost.is_finite() and cost >= 0:
            return cost, "measured"
    return run_usd, "estimated_accounting_unknown"
