"""Finding identity: which checks share a finding, and the events processing a run owes.

Keys are the production digests; events come from `owed_events` and are
folded with `ContinuousState.apply`, so processing a run twice must add
nothing and a second violating run must add exactly one occurrence.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest
from dissclaimer.continuous._findings import finding_key, owed_events, property_key
from dissclaimer.continuous._journal import ContinuousState
from dissclaimer.continuous._models import (
    BindingKey,
    CampaignLimits,
    CheckOutcomeTag,
    CheckScope,
    FindingRecurred,
    RunEnded,
    RunScheduled,
    RunStarted,
    ServiceStarted,
    SessionSettings,
    run_id_of,
)
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

_T0: Final = datetime(2026, 10, 1, tzinfo=UTC)
_DOMAIN: Final[dict[str, JsonValue]] = {
    "metric": "acc",
    "statistic": "mean",
    "band": {"lower": 0.5},
}
_PARAMS: Final[dict[str, JsonValue]] = {"metric": "acc", "n_seeds": 2}
_BINDING: Final = BindingKey(
    claim_id="C1", family_id="seed_resampling", family_version="1", params_digest="c" * 64
)


def _key(
    domain: dict[str, JsonValue] = _DOMAIN,
    binding: BindingKey = _BINDING,
    params: dict[str, JsonValue] = _PARAMS,
    *,
    claim_id: str = "C1",
    kind: str = "invariant",
    version: str = "1",
) -> str:
    return finding_key(claim_id, kind, version, domain, binding, params)


@pytest.mark.parametrize(
    "other",
    [
        _key(domain={**_DOMAIN, "band": {"lower": 0.6}}),
        _key(params={**_PARAMS, "n_seeds": 3}),
        _key(binding=_BINDING.model_copy(update={"family_id": "order_permutation"})),
        _key(binding=_BINDING.model_copy(update={"family_version": "2"})),
        _key(claim_id="C2"),
        _key(kind="monotonic"),
        _key(version="2"),
    ],
    ids=["domain", "params", "family", "family-version", "claim", "kind", "relation-version"],
)
def test_a_different_property_or_family_binding_is_a_different_finding(other: str) -> None:
    assert other != _key()


def test_one_property_under_two_bindings_shares_its_property_key_only() -> None:
    other_params = {**_PARAMS, "metric": "loss"}

    assert property_key("C1", "invariant", "1", _DOMAIN) == property_key(
        "C1", "invariant", "1", dict(reversed(list(_DOMAIN.items())))
    )
    assert _key() != _key(params=other_params)


def _with_ended_runs(count: int) -> ContinuousState:
    state = ContinuousState()
    state.apply(
        ServiceStarted(
            seq=0, at=_T0, settings=SessionSettings(limits=CampaignLimits(max_runs=99)), pid=1
        )
    )
    for attempt in range(1, count + 1):
        run_id = run_id_of(state.next_seq)
        state.apply(
            RunScheduled(
                seq=state.next_seq,
                at=_T0,
                run_id=run_id,
                binding_key=_BINDING,
                attempt=attempt,
                reserved_usd=Decimal(1),
                admission_day=date(2026, 10, 1),
            )
        )
        state.apply(RunStarted(seq=state.next_seq, at=_T0, run_id=run_id, pid=3))
        state.apply(
            RunEnded(
                seq=state.next_seq,
                at=_T0,
                run_id=run_id,
                status="complete",
                report_status="complete",
                reason_code=None,
                detail="",
                charged_usd=Decimal(0),
                charge_basis="measured",
                seconds=1.0,
            )
        )
    return state


def _process(
    state: ContinuousState, run_id: str, scope: CheckScope, outcome: CheckOutcomeTag
) -> int:
    """Fold what checking `run_id` owes; the number of events added."""

    events = owed_events(
        state,
        run_id=run_id,
        scope=scope,
        key=_key(),
        outcome=outcome,
        reason=None,
        record_path=Path("runs") / run_id / "records" / "x.json" if outcome == "violated" else None,
        seq=state.next_seq,
        at=_T0,
    )
    for event in events:
        state.apply(event)
    return len(events)


_OUTCOMES: Final[list[CheckOutcomeTag]] = [
    "holds",
    "violated",
    "inconclusive",
    "no_verdict",
    "check_error",
]


@given(
    outcomes=st.lists(st.sampled_from(_OUTCOMES), min_size=1, max_size=5),
    repeats=st.lists(st.integers(min_value=0, max_value=4), max_size=5),
    scope=st.sampled_from(["run", "cumulative"]),
)
def test_reprocessing_adds_nothing_and_each_violating_run_adds_one_occurrence(
    outcomes: list[CheckOutcomeTag], repeats: list[int], scope: CheckScope
) -> None:
    state = _with_ended_runs(len(outcomes))
    run_ids = list(state.runs)
    for run_id, outcome in zip(run_ids, outcomes, strict=True):
        _process(state, run_id, scope, outcome)
    for index in repeats:
        run_id = run_ids[index % len(run_ids)]
        assert _process(state, run_id, scope, outcomes[index % len(run_ids)]) == 0

    violating = [
        run_id for run_id, outcome in zip(run_ids, outcomes, strict=True) if outcome == "violated"
    ]
    finding = state.findings.get((scope, _key()))
    if not violating:
        assert finding is None
        return
    assert finding is not None
    assert [run_id for run_id, _ in finding.occurrences] == violating
    assert state.checked_counts(scope, _key()) == (len(violating), len(outcomes))
    assert len(state.findings) == 1


def test_a_check_journaled_before_a_crash_still_owes_its_finding() -> None:
    state = _with_ended_runs(2)
    first, second = list(state.runs)
    _process(state, first, "run", "violated")
    record = Path("runs") / second / "records" / "x.json"
    checked_only = owed_events(
        state,
        run_id=second,
        scope="run",
        key=_key(),
        outcome="violated",
        reason=None,
        record_path=record,
        seq=state.next_seq,
        at=_T0,
    )
    state.apply(checked_only[0])

    owed = owed_events(
        state,
        run_id=second,
        scope="run",
        key=_key(),
        outcome="holds",
        reason=None,
        record_path=None,
        seq=state.next_seq,
        at=_T0,
    )

    assert [type(event) for event in owed] == [FindingRecurred]
    state.apply(owed[0])
    assert state.findings[("run", _key())].occurrences[-1] == (second, record)


def test_a_cumulative_violation_never_merges_with_the_per_run_finding() -> None:
    state = _with_ended_runs(1)
    (run_id,) = list(state.runs)
    _process(state, run_id, "run", "violated")
    _process(state, run_id, "cumulative", "violated")

    assert set(state.findings) == {("run", _key()), ("cumulative", _key())}
    assert len({finding.finding_id for finding in state.findings.values()}) == 2
