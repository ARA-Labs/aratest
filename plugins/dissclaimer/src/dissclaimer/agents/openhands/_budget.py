"""The budget policy: whether a run may continue, given what was actually observed.

The policy is pure. The session feeds it explicit observations of the remote
conversation's accumulated cost, when each was taken, the elapsed time, and
whether cancellation was requested, and it answers continue or stop. It
never estimates a cost: accounting that cannot be trusted stops the run and
is reported as unresolved.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from dissclaimer.agents.openhands._config import BillingMode, BudgetConfig

StopCause = Literal["cost_exhausted", "wall_timeout", "cancelled", "accounting_failed"]
"""Why the policy stopped a run."""

AccountingState = Literal["measured", "subscription", "unresolved"]
"""Whether native metered cost or subscription token observations are trusted."""


class CostObservation(BaseModel, frozen=True, extra="forbid"):
    """One read of the remote conversation's accumulated usage.

    `cost_usd` is `None` when the runtime reported no cost at all, and may be
    any float the runtime reported, including invalid ones the policy
    refuses. `tokens` counts prompt and completion tokens so far, or is `None`
    when the runtime did not provide token usage.
    `observed_at` is the monotonic time at which the read succeeded.
    `native_receipts_complete` is unset for provisional reads. A false terminal
    value preserves observed tokens while refusing to certify total consumption.
    """

    cost_usd: float | None
    tokens: Annotated[int, Field(ge=0)] | None
    observed_at: float
    native_receipts_complete: bool | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class BudgetDecision(BaseModel, frozen=True, extra="forbid"):
    """Continue (`cause is None`) or stop, and whether the cost so far is trusted."""

    cause: StopCause | None
    accounting: AccountingState
    detail: str = ""

    @property
    def stop(self) -> bool:
        """Whether the run must stop."""

        return self.cause is not None


def accounting_problem(
    latest: CostObservation | None,
    previous: CostObservation | None,
    *,
    billing_mode: BillingMode = "metered",
) -> str | None:
    """Why the accumulated usage cannot be trusted.

    Metered execution needs valid, nondecreasing, priced USD accounting.
    Subscription execution instead needs nonmissing, nondecreasing tokens;
    SDK dollar estimates do not establish or invalidate a subscription bill.
    """

    if latest is None:
        return "no cost has been observed"
    if billing_mode == "subscription":
        if latest.native_receipts_complete is False:
            return "the native inference ended without complete token receipts"
        if latest.tokens is None:
            return "the runtime reported no subscription token usage"
        if previous is not None and previous.tokens is not None and latest.tokens < previous.tokens:
            return "the reported token count decreased"
        return None
    cost = latest.cost_usd
    if cost is None:
        return "the runtime reported no cost"
    if not math.isfinite(cost):
        return "the runtime reported a nonfinite cost"
    if cost < 0:
        return "the runtime reported a negative cost"
    if cost == 0 and latest.tokens is None:
        return "zero cost has no token observation to establish priced usage"
    if latest.tokens is not None and latest.tokens > 0 and cost == 0:
        return "tokens were spent at zero cost: the runtime has no price for the model"
    if previous is not None:
        previous_cost = previous.cost_usd
        if previous_cost is not None and math.isfinite(previous_cost) and cost < previous_cost:
            return "the reported cost decreased"
        if (
            latest.tokens is not None
            and previous.tokens is not None
            and latest.tokens < previous.tokens
        ):
            return "the reported token count decreased"
    return None


def decide(
    limits: BudgetConfig,
    *,
    now: float,
    started_at: float,
    latest: CostObservation | None,
    previous: CostObservation | None,
    cancel_requested: bool,
    billing_mode: BillingMode = "metered",
) -> BudgetDecision:
    """Whether a run that started at `started_at` may continue at `now`.

    Missing, invalid, decreasing or stale accounting stops as unresolved.
    Metered execution checks USD cost; subscription execution checks tokens
    and ignores SDK prices. Cancellation, wall time and iteration limits
    remain controls in both modes. Before the first metered observation,
    the run start counts as the last fresh moment. Times are monotonic seconds.
    """

    if billing_mode == "metered" and limits.max_cost_usd is None:
        raise ValueError("metered execution requires a positive cost limit")
    trusted: AccountingState = "subscription" if billing_mode == "subscription" else "measured"
    last_fresh = started_at if latest is None else latest.observed_at
    if billing_mode == "subscription" and (not math.isfinite(last_fresh) or last_fresh > now):
        return BudgetDecision(
            cause="accounting_failed",
            accounting="unresolved",
            detail="the subscription usage observation time is invalid",
        )
    if now - last_fresh > limits.max_accounting_staleness_seconds:
        return BudgetDecision(
            cause="accounting_failed",
            accounting="unresolved",
            detail=f"no fresh cost observation for {now - last_fresh:.1f} seconds",
        )
    if latest is not None or billing_mode == "subscription":
        problem = accounting_problem(latest, previous, billing_mode=billing_mode)
        if problem is not None:
            return BudgetDecision(
                cause="accounting_failed", accounting="unresolved", detail=problem
            )
    if cancel_requested:
        return BudgetDecision(
            cause="cancelled", accounting=trusted, detail="cancellation requested"
        )
    if (
        billing_mode == "metered"
        and limits.max_cost_usd is not None
        and latest is not None
        and latest.cost_usd is not None
        and latest.cost_usd >= limits.max_cost_usd
    ):
        return BudgetDecision(
            cause="cost_exhausted",
            accounting="measured",
            detail=(
                f"cost {latest.cost_usd:.6f} USD reached the limit {limits.max_cost_usd:.6f} USD"
            ),
        )
    if now - started_at >= limits.max_wall_seconds:
        return BudgetDecision(
            cause="wall_timeout",
            accounting=trusted,
            detail=f"wall time reached the limit of {limits.max_wall_seconds:.1f} seconds",
        )
    return BudgetDecision(cause=None, accounting=trusted)
