"""Choosing the next binding to run, and retiring bindings that keep failing.

`next_binding` picks, among the eligible bindings, the one with the fewest
ended runs, then the one started least recently, then by key, so a resumed
service makes the same choices. `retirement` reads a binding's run classes
since it last became schedulable and says whether it leaves the pool.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, assert_never

from aratest.experiments import GenerationReasonCode
from dissclaimer.continuous._models import BindingKey, RetirementReason, RunClass, RunStatus

if TYPE_CHECKING:
    from dissclaimer.continuous._journal import ContinuousState

_EARLIEST: Final[datetime] = datetime.min.replace(tzinfo=UTC)
_ENVIRONMENT_CODES: Final[frozenset[GenerationReasonCode]] = frozenset(
    {"environment_unbuildable", "baseline_not_reproduced"}
)
ENVIRONMENT_LIMIT: Final[int] = 2
"""Trailing environment failures that retire a binding."""
FAILURE_LIMIT: Final[int] = 3
"""Trailing failures of either kind that retire a binding."""


@dataclass(frozen=True, slots=True)
class BindingFilter:
    """The `--claim` and `--family` filters; an empty tuple admits every value."""

    claims: tuple[str, ...] = ()
    families: tuple[str, ...] = ()

    def admits(self, key: BindingKey) -> bool:
        """Whether `key` matches both filters."""

        return (not self.claims or key.claim_id in self.claims) and (
            not self.families or key.family_id in self.families
        )


def run_class(status: RunStatus, reason_code: GenerationReasonCode | None) -> RunClass:
    """How a run that ended with `status` (and its report's `reason_code`) counts toward retirement.

    Complete and incomplete runs are successes; a declined run retires its
    binding at once; a failure to build the environment or reproduce the
    baseline is an environment failure; any other failure, an adapter error,
    and a timeout are failures; cancelled and interrupted runs are neutral.
    """

    match status:
        case "complete" | "incomplete":
            return "success"
        case "declined":
            return "declined"
        case "failed":
            return "environment" if reason_code in _ENVIRONMENT_CODES else "failure"
        case "adapter_error" | "timeout":
            return "failure"
        case "cancelled" | "interrupted":
            return "neutral"
        case _:
            assert_never(status)


def retirement(classes: Sequence[RunClass]) -> RetirementReason | None:
    """Whether a binding whose runs ended as `classes` (oldest first) retires, and why.

    Neutral runs are ignored. The latest counted run being declined retires
    at once; otherwise the binding retires after `ENVIRONMENT_LIMIT` trailing
    environment failures, or after `FAILURE_LIMIT` trailing failures of
    either kind. A success resets both counts.
    """

    counted = [item for item in classes if item != "neutral"]
    if counted and counted[-1] == "declined":
        return "declined"
    environment = failures = 0
    for item in reversed(counted):
        if item not in ("environment", "failure"):
            break
        failures += 1
        if item == "environment" and environment == failures - 1:
            environment += 1
    if environment >= ENVIRONMENT_LIMIT:
        return "environment"
    if failures >= FAILURE_LIMIT:
        return "repeated_failure"
    return None


def eligible(
    state: ContinuousState, bindings: Iterable[BindingKey], filters: BindingFilter
) -> tuple[BindingKey, ...]:
    """The schedulable `bindings` that match `filters`, are not retired, and are not in flight."""

    return tuple(
        key
        for key in bindings
        if filters.admits(key) and state.retired(key) is None and not state.busy(key)
    )


def next_binding(
    state: ContinuousState, bindings: Iterable[BindingKey], filters: BindingFilter
) -> BindingKey | None:
    """The eligible binding to run next, or `None` when none is eligible.

    The order is the smallest `(ended runs, last start, claim ID, family ID,
    family version, params digest)`; a binding never started sorts first
    among equals.
    """

    def order(key: BindingKey) -> tuple[int, datetime, str, str, str, str]:
        history = state.bindings.get(key)
        ended = 0 if history is None else history.ended_runs
        started = None if history is None else history.last_started_at
        return (
            ended,
            started or _EARLIEST,
            key.claim_id,
            key.family_id,
            key.family_version,
            key.params_digest,
        )

    candidates = eligible(state, bindings, filters)
    return min(candidates, key=order) if candidates else None
