"""Choosing the next binding and retiring bindings, on states folded from real journal events.

Each history is a sequence of runs, each scheduled, started, ended with a
status, and processed through `ContinuousState.apply`; selection and
retirement then read the folded state.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final, get_args

import pytest
from dissclaimer.continuous._journal import ContinuousState, JournalError, fold
from dissclaimer.continuous._models import (
    BindingKey,
    BindingReactivated,
    BindingRetired,
    CampaignLimits,
    Event,
    RunClass,
    RunEnded,
    RunProcessed,
    RunScheduled,
    RunStarted,
    RunStatus,
    ServiceStarted,
    SessionSettings,
    run_id_of,
)
from dissclaimer.continuous._select import BindingFilter, next_binding, retirement, run_class
from hypothesis import given
from hypothesis import strategies as st

_T0: Final = datetime(2026, 10, 1, 12, tzinfo=UTC)
_KEYS: Final = tuple(
    BindingKey(
        claim_id=f"C{index}",
        family_id="seed_resampling" if index % 2 else "null_calibration",
        family_version="1",
        params_digest=f"{index:064x}",
    )
    for index in range(4)
)
_STATUSES: Final[tuple[RunStatus, ...]] = get_args(RunStatus)


class _Journal:
    """Events built in order, each numbered by its position."""

    def __init__(self) -> None:
        self.events: list[Event] = [
            ServiceStarted(
                seq=0,
                at=_T0,
                settings=SessionSettings(limits=CampaignLimits(max_runs=100)),
                pid=1,
            )
        ]

    def _at(self) -> datetime:
        return _T0 + timedelta(seconds=len(self.events))

    def schedule(self, key: BindingKey) -> str:
        seq = len(self.events)
        attempt = 1 + sum(
            1 for e in self.events if isinstance(e, RunScheduled) and e.binding_key == key
        )
        self.events.append(
            RunScheduled(
                seq=seq,
                at=self._at(),
                run_id=run_id_of(seq),
                binding_key=key,
                attempt=attempt,
                reserved_usd=Decimal(1),
                admission_day=date(2026, 10, 1),
            )
        )
        return run_id_of(seq)

    def start(self, run_id: str) -> None:
        self.events.append(RunStarted(seq=len(self.events), at=self._at(), run_id=run_id, pid=7))

    def end(self, run_id: str, status: RunStatus, *, processed: bool = True) -> None:
        self.events.append(
            RunEnded(
                seq=len(self.events),
                at=self._at(),
                run_id=run_id,
                status=status,
                report_status=None,
                reason_code="environment_unbuildable" if status == "failed" else None,
                detail="",
                charged_usd=Decimal(1),
                charge_basis="estimated_untrusted_agent",
                seconds=1.0,
            )
        )
        if processed:
            self.events.append(RunProcessed(seq=len(self.events), at=self._at(), run_id=run_id))

    def run(self, key: BindingKey, status: RunStatus) -> None:
        run_id = self.schedule(key)
        self.start(run_id)
        self.end(run_id, status)


@given(
    history=st.lists(
        st.tuples(st.sampled_from(_KEYS), st.sampled_from(["complete", "incomplete"])),
        max_size=12,
    ),
    busy=st.sets(st.sampled_from(_KEYS), max_size=2),
    retired=st.sets(st.sampled_from(_KEYS), max_size=2),
)
def test_the_next_binding_has_the_fewest_ended_runs_and_is_never_busy_or_retired(
    history: list[tuple[BindingKey, RunStatus]],
    busy: set[BindingKey],
    retired: set[BindingKey],
) -> None:
    journal = _Journal()
    for key, status in history:
        journal.run(key, status)
    for key in sorted(retired, key=lambda item: item.claim_id):
        if any(isinstance(e, RunScheduled) and e.binding_key == key for e in journal.events):
            journal.events.append(
                BindingRetired(
                    seq=len(journal.events), at=journal._at(), binding_key=key, reason="declined"
                )
            )
    for key in sorted(busy - retired, key=lambda item: item.claim_id):
        journal.start(journal.schedule(key))
    state = fold(journal.events)

    chosen = next_binding(state, _KEYS, BindingFilter())

    eligible = [k for k in _KEYS if state.retired(k) is None and not state.busy(k)]
    if not eligible:
        assert chosen is None
        return
    assert chosen in eligible
    ended = {k: state.bindings[k].ended_runs if k in state.bindings else 0 for k in _KEYS}
    assert ended[chosen] == min(ended[k] for k in eligible)


def test_filters_exclude_bindings_and_ties_go_to_the_least_recently_started() -> None:
    journal = _Journal()
    journal.run(_KEYS[0], "complete")
    journal.run(_KEYS[1], "complete")
    state = fold(journal.events)

    assert next_binding(state, _KEYS[:2], BindingFilter()) == _KEYS[0]
    assert next_binding(state, _KEYS, BindingFilter(claims=("C1",))) == _KEYS[1]
    assert next_binding(state, _KEYS, BindingFilter(families=("nothing",))) is None


_CLASSES: Final[tuple[RunClass, ...]] = get_args(RunClass)


@given(
    classes=st.lists(st.sampled_from(_CLASSES), max_size=8),
    neutral_at=st.lists(st.integers(min_value=0, max_value=8), max_size=4),
)
def test_neutral_runs_never_change_retirement(
    classes: list[RunClass], neutral_at: list[int]
) -> None:
    padded = list(classes)
    for index in neutral_at:
        padded.insert(min(index, len(padded)), "neutral")

    assert retirement(padded) == retirement(classes)


@given(prefix=st.lists(st.sampled_from(_CLASSES), max_size=6))
def test_a_trailing_success_never_retires_and_a_trailing_decline_always_does(
    prefix: list[RunClass],
) -> None:
    assert retirement([*prefix, "success"]) is None
    assert retirement([*prefix, "declined"]) == "declined"


@pytest.mark.parametrize(
    ("classes", "expected"),
    [
        (["environment"], None),
        (["environment", "environment"], "environment"),
        (["failure", "environment", "environment"], "environment"),
        (["environment", "failure"], None),
        (["environment", "failure", "environment"], "repeated_failure"),
        (["failure", "failure"], None),
        (["failure", "failure", "failure"], "repeated_failure"),
        (["failure", "success", "failure", "failure"], None),
    ],
)
def test_trailing_failures_retire_after_two_environment_or_three_of_either_kind(
    classes: list[RunClass], expected: str | None
) -> None:
    assert retirement(classes) == expected


@given(statuses=st.lists(st.sampled_from(_STATUSES), min_size=1, max_size=6))
def test_ended_runs_fold_into_the_classes_retirement_reads(statuses: list[RunStatus]) -> None:
    journal = _Journal()
    for status in statuses:
        journal.run(_KEYS[0], status)
    state = fold(journal.events)

    history = state.bindings[_KEYS[0]]
    assert history.ended_runs == len(statuses)
    assert history.classes == [
        run_class(status, "environment_unbuildable" if status == "failed" else None)
        for status in statuses
    ]


def test_a_retired_binding_cannot_be_scheduled_until_reactivated_with_fresh_counts() -> None:
    journal = _Journal()
    journal.run(_KEYS[0], "failed")
    journal.run(_KEYS[0], "failed")
    state = fold(journal.events)
    assert retirement(state.bindings[_KEYS[0]].classes) == "environment"
    journal.events.append(
        BindingRetired(
            seq=len(journal.events), at=journal._at(), binding_key=_KEYS[0], reason="environment"
        )
    )
    retired_state = fold(journal.events)

    assert next_binding(retired_state, _KEYS[:1], BindingFilter()) is None
    with pytest.raises(JournalError):
        _schedule_on(retired_state, _KEYS[0])

    journal.events.append(
        BindingReactivated(seq=len(journal.events), at=journal._at(), binding_key=_KEYS[0])
    )
    reactivated = fold(journal.events)
    assert reactivated.bindings[_KEYS[0]].classes == []
    assert next_binding(reactivated, _KEYS[:1], BindingFilter()) == _KEYS[0]


def _schedule_on(state: ContinuousState, key: BindingKey) -> None:
    seq = state.next_seq
    state.apply(
        RunScheduled(
            seq=seq,
            at=_T0,
            run_id=run_id_of(seq),
            binding_key=key,
            attempt=state.bindings[key].scheduled + 1,
            reserved_usd=Decimal(1),
            admission_day=date(2026, 10, 1),
        )
    )
