"""The journal on disk: torn tails, corruption, sequence gaps, and the transitions a fold refuses.

Events are appended with the production `append` into a `TemporaryDirectory`
and read back with `read`; damage is made by writing bytes to the file.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

import pytest
from dissclaimer.continuous._journal import JournalError, append, encode, fold, read
from dissclaimer.continuous._models import (
    BindingKey,
    CampaignLimits,
    CleanupConfirmed,
    CleanupUnresolved,
    Event,
    PropertyChecked,
    RunAbandoned,
    RunEnded,
    RunProcessed,
    RunScheduled,
    RunStarted,
    ServiceStarted,
    SessionSettings,
)

_T0: Final = datetime(2026, 10, 1, tzinfo=UTC)
_KEY: Final = BindingKey(
    claim_id="C1", family_id="seed_resampling", family_version="1", params_digest="a" * 64
)
_FINDING: Final = "b" * 64


def _started(seq: int = 0) -> ServiceStarted:
    return ServiceStarted(
        seq=seq, at=_T0, settings=SessionSettings(limits=CampaignLimits(max_runs=5)), pid=1
    )


def _scheduled(seq: int, attempt: int = 1) -> RunScheduled:
    return RunScheduled(
        seq=seq,
        at=_T0,
        run_id=f"r{seq:010d}",
        binding_key=_KEY,
        attempt=attempt,
        reserved_usd=Decimal("1.5"),
        admission_day=date(2026, 10, 1),
    )


def _ended(seq: int, run_id: str = "r0000000001", charged: str = "0.25") -> RunEnded:
    return RunEnded(
        seq=seq,
        at=_T0,
        run_id=run_id,
        status="complete",
        report_status="complete",
        reason_code=None,
        detail="",
        charged_usd=Decimal(charged),
        charge_basis="measured",
        seconds=3.0,
    )


def _committed() -> list[Event]:
    return [
        _started(),
        _scheduled(1),
        RunStarted(seq=2, at=_T0, run_id="r0000000001", pid=9),
        _ended(3),
    ]


def _write(path: Path, events: list[Event]) -> None:
    for event in events:
        append(path, event)


@pytest.mark.parametrize("fragment", [b"{", b'{"seq": 4, "event": "run_proc', b"\xff\xfe"])
def test_a_torn_final_fragment_is_ignored_by_readers_and_truncated_by_repair(
    fragment: bytes,
) -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "journal.jsonl"
        _write(path, _committed())
        with path.open("ab") as handle:
            handle.write(fragment)

        assert read(path, repair=False) == tuple(_committed())
        assert path.read_bytes().endswith(fragment)
        assert read(path, repair=True) == tuple(_committed())
        append(path, RunProcessed(seq=4, at=_T0, run_id="r0000000001"))
        assert len(read(path, repair=False)) == 5


def _corrupt_last(lines: list[bytes]) -> None:
    lines[-1] = lines[-1][:-2] + b"\n"


def _gap(lines: list[bytes]) -> None:
    lines.append(encode(RunProcessed(seq=9, at=_T0, run_id="r0000000001")))


def _duplicate_key(lines: list[bytes]) -> None:
    lines[-1] = lines[-1].replace(b'{"at"', b'{"seq":3,"at"', 1)


def _charged_twice(lines: list[bytes]) -> None:
    lines.append(encode(_ended(4)))


def _ended_before_started(lines: list[bytes]) -> None:
    del lines[2:]
    lines.append(encode(_ended(2)))


def _not_named_after_its_event(lines: list[bytes]) -> None:
    lines[1] = encode(_scheduled(1).model_copy(update={"run_id": "r0000000007"}))


@pytest.mark.parametrize(
    "damage",
    [
        _corrupt_last,
        _gap,
        _duplicate_key,
        _charged_twice,
        _ended_before_started,
        _not_named_after_its_event,
    ],
)
def test_a_terminated_bad_line_or_misfit_event_fails_the_read_even_at_the_end(
    damage: Callable[[list[bytes]], None],
) -> None:
    lines = [encode(event) for event in _committed()]
    damage(lines)
    with TemporaryDirectory() as directory:
        path = Path(directory) / "journal.jsonl"
        path.write_bytes(b"".join(lines))

        with pytest.raises(JournalError):
            read(path, repair=True)
        assert path.read_bytes() == b"".join(lines)


def test_recovery_sees_scheduled_and_ended_runs_and_their_reservations() -> None:
    events: list[Event] = [
        *_committed(),
        _scheduled(4, attempt=2),
        _started(5),
    ]
    state = fold(events)

    assert [run.run_id for run in state.runs_in("ended")] == ["r0000000001"]
    assert [run.run_id for run in state.runs_in("scheduled")] == ["r0000000004"]
    assert state.outstanding_usd == Decimal("1.5")
    assert state.charged_total == Decimal("0.25")

    state.apply(RunAbandoned(seq=6, at=_T0, run_id="r0000000004"))
    assert state.outstanding_usd == 0
    assert state.admitted == 1


def test_a_run_with_unresolved_cleanup_holds_its_reservation_until_confirmed() -> None:
    state = fold(_committed()[:3])
    state.apply(CleanupUnresolved(seq=3, at=_T0, run_id="r0000000001", detail="container"))

    with pytest.raises(JournalError):
        state.apply(_ended(4))
    assert state.outstanding_usd == Decimal("1.5")

    state.apply(CleanupConfirmed(seq=4, at=_T0, run_id="r0000000001", source="operator"))
    state.apply(_ended(5))
    assert (state.outstanding_usd, state.charged_total) == (0, Decimal("0.25"))


def test_a_property_is_checked_once_per_run_and_scope() -> None:
    check = PropertyChecked(
        seq=4,
        at=_T0,
        run_id="r0000000001",
        scope="run",
        finding_key=_FINDING,
        outcome="holds",
    )
    state = fold([*_committed(), check])

    with pytest.raises(JournalError):
        state.apply(check.model_copy(update={"seq": 5}))
    state.apply(check.model_copy(update={"seq": 5, "scope": "cumulative"}))
    assert len(state.checks) == 2
