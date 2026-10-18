"""The append-only journal and the state it folds to.

`journal.jsonl` is the source of truth of a campaign: one canonical-JSON
event per line, numbered 0, 1, 2, ... without gaps. Only the running `start`
appends, and it syncs each line before acting on it. `fold` replays the
events through `ContinuousState.apply`, which refuses any event that does not
fit the state it finds, so a journal that reads is a journal that folds.

A final line without its newline is a torn write: `read` repairs it (under
the service lock) by truncating it, and readers without the lock ignore it.
A newline-terminated line that does not validate is corruption, even at the
end of the file.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final, Literal, assert_never

from pydantic import TypeAdapter, ValidationError

from aratest.claims import NoVerdictReason
from aratest.experiments import GenerationReasonCode, GenerationStatus
from aratest.persistence import canonical_json_bytes, durable_fsync, fsync_directory
from dissclaimer.continuous._models import (
    BindingKey,
    BindingReactivated,
    BindingRetired,
    CancelCause,
    CancelRequested,
    ChargeBasis,
    CheckOutcomeTag,
    CheckScope,
    CleanupConfirmed,
    CleanupUnresolved,
    Event,
    FindingOpened,
    FindingRecurred,
    PropertyChecked,
    RetirementReason,
    RunAbandoned,
    RunClass,
    RunEnded,
    RunProcessed,
    RunScheduled,
    RunStarted,
    RunStatus,
    ServiceStarted,
    ServiceStopped,
    SessionSettings,
    StopAcknowledged,
    finding_id_of,
    run_id_of,
)
from dissclaimer.continuous._select import run_class

_EVENTS: Final[TypeAdapter[Event]] = TypeAdapter(Event)

RunPhase = Literal["scheduled", "abandoned", "started", "cleanup_unresolved", "ended", "processed"]
"""Where a run is in its life, as its events say."""

IN_FLIGHT: Final[frozenset[RunPhase]] = frozenset({"scheduled", "started", "cleanup_unresolved"})
"""The phases that hold a reservation and keep the run's binding busy."""


class JournalError(Exception):
    """The journal cannot be read: a corrupt line, a sequence gap, or an invalid transition."""


@dataclass(slots=True)
class RunState:
    """One run, as its events left it."""

    run_id: str
    binding_key: BindingKey
    attempt: int
    reserved_usd: Decimal
    admission_day: date
    scheduled_at: datetime
    phase: RunPhase = "scheduled"
    pid: int | None = None
    started_at: datetime | None = None
    cancel_cause: CancelCause | None = None
    cleanup: Literal["none", "unresolved", "confirmed"] = "none"
    status: RunStatus | None = None
    report_status: GenerationStatus | None = None
    reason_code: GenerationReasonCode | None = None
    charged_usd: Decimal | None = None
    charge_basis: ChargeBasis | None = None


@dataclass(slots=True)
class BindingState:
    """One binding's history: ended runs, the last start, retirement, and recent run classes.

    `classes` holds the classes of the runs ended since the binding last
    became schedulable, oldest first.
    """

    scheduled: int = 0
    ended_runs: int = 0
    last_started_at: datetime | None = None
    classes: list[RunClass] = field(default_factory=list)
    retired: RetirementReason | None = None


@dataclass(frozen=True, slots=True)
class CheckState:
    """One journaled property check."""

    outcome: CheckOutcomeTag
    reason: NoVerdictReason | None
    record_path: Path | None


@dataclass(slots=True)
class FindingState:
    """One deduplicated finding and every run it occurred in, in order."""

    finding_id: str
    scope: CheckScope
    finding_key: str
    occurrences: list[tuple[str, Path]] = field(default_factory=list)


@dataclass(slots=True)
class ContinuousState:
    """The fold of a journal: runs, bindings, the ledger, checks, findings, and the session.

    `processed` lists run IDs in the order their processing finished, which is
    the order their batches entered the cumulative checks.

    `apply` takes the next event, checks that it fits, and updates the state
    in place; it raises `JournalError` and changes nothing when the event
    does not fit. `fold` builds a state from a whole journal.
    """

    next_seq: int = 0
    runs: dict[str, RunState] = field(default_factory=dict)
    bindings: dict[BindingKey, BindingState] = field(default_factory=dict)
    checks: dict[tuple[str, CheckScope, str], CheckState] = field(default_factory=dict)
    findings: dict[tuple[CheckScope, str], FindingState] = field(default_factory=dict)
    finding_ids: dict[str, tuple[CheckScope, str]] = field(default_factory=dict)
    session_seq: int | None = None
    session_settings: SessionSettings | None = None
    session_open: bool = False
    last_stop: ServiceStopped | None = None
    acknowledged: set[str] = field(default_factory=set)
    processed: list[str] = field(default_factory=list)
    charged_total: Decimal = Decimal(0)
    charged_by_day: dict[date, Decimal] = field(default_factory=dict)

    # Derived views.

    def runs_in(self, *phases: RunPhase) -> tuple[RunState, ...]:
        """The runs whose phase is one of `phases`, in scheduling order."""

        return tuple(run for run in self.runs.values() if run.phase in phases)

    @property
    def outstanding_usd(self) -> Decimal:
        """The sum of every reservation not yet settled."""

        return sum((run.reserved_usd for run in self.runs_in(*IN_FLIGHT)), Decimal(0))

    @property
    def admitted(self) -> int:
        """Runs scheduled in this campaign, minus those abandoned before starting."""

        return sum(1 for run in self.runs.values() if run.phase != "abandoned")

    def charged_on(self, day: date) -> Decimal:
        """The settled charges of the runs admitted on UTC `day`."""

        return self.charged_by_day.get(day, Decimal(0))

    def busy(self, key: BindingKey) -> bool:
        """Whether a run of `key` holds a reservation."""

        return any(run.binding_key == key for run in self.runs_in(*IN_FLIGHT))

    def retired(self, key: BindingKey) -> RetirementReason | None:
        """Why `key` is retired, or `None` when it is not."""

        state = self.bindings.get(key)
        return None if state is None else state.retired

    def check_of(self, run_id: str, scope: CheckScope, finding_key: str) -> CheckState | None:
        """The journaled check of `finding_key` in `scope` on `run_id`, if any."""

        return self.checks.get((run_id, scope, finding_key))

    def occurred_in(self, scope: CheckScope, finding_key: str, run_id: str) -> bool:
        """Whether the finding of `finding_key` in `scope` already lists `run_id`."""

        finding = self.findings.get((scope, finding_key))
        return finding is not None and any(run == run_id for run, _ in finding.occurrences)

    def checked_counts(self, scope: CheckScope, finding_key: str) -> tuple[int, int]:
        """`(violated, checked)`: how many journaled checks of the key were violated, of all."""

        outcomes = [
            check.outcome
            for (_, check_scope, key), check in self.checks.items()
            if check_scope == scope and key == finding_key
        ]
        return sum(1 for outcome in outcomes if outcome == "violated"), len(outcomes)

    # Transitions.

    def _run(self, run_id: str, *phases: RunPhase) -> RunState:
        run = self.runs.get(run_id)
        if run is None:
            raise JournalError(f"run {run_id} was never scheduled")
        if run.phase not in phases:
            raise JournalError(f"run {run_id} is {run.phase}, not {' or '.join(phases)}")
        return run

    def _need_session(self, event: Event) -> None:
        if not self.session_open:
            raise JournalError(f"{event.event} outside a session")

    def apply(self, event: Event) -> None:
        """Fold one more event into the state; raise `JournalError` if it does not fit.

        A refused event leaves the state unchanged: every check runs before
        anything is updated.
        """

        if event.seq != self.next_seq:
            raise JournalError(f"event {event.seq} follows event {self.next_seq - 1}")
        if self.next_seq == 0 and not isinstance(event, ServiceStarted):
            raise JournalError("the journal does not begin with service_started")
        match event:
            case ServiceStarted():
                self.session_seq = event.seq
                self.session_settings = event.settings
                self.session_open = True
            case ServiceStopped():
                self._need_session(event)
                self.session_open = False
                self.last_stop = event
            case StopAcknowledged():
                self._need_session(event)
                if event.nonce in self.acknowledged:
                    raise JournalError(f"stop request {event.nonce} is acknowledged twice")
                self.acknowledged.add(event.nonce)
            case RunScheduled():
                self._schedule(event)
            case RunAbandoned():
                self._need_session(event)
                self._run(event.run_id, "scheduled").phase = "abandoned"
            case RunStarted():
                self._need_session(event)
                run = self._run(event.run_id, "scheduled")
                run.phase, run.pid, run.started_at = "started", event.pid, event.at
                self.bindings[run.binding_key].last_started_at = event.at
            case CancelRequested():
                run = self._run(event.run_id, "started")
                if run.cancel_cause is None:
                    run.cancel_cause = event.cause
            case CleanupUnresolved():
                run = self._run(event.run_id, "started")
                run.phase, run.cleanup = "cleanup_unresolved", "unresolved"
            case CleanupConfirmed():
                run = self._run(event.run_id, "started", "cleanup_unresolved")
                run.phase, run.cleanup = "started", "confirmed"
            case RunEnded():
                self._end(event)
            case PropertyChecked():
                self._checked(event)
            case FindingOpened():
                self._opened(event)
            case FindingRecurred():
                self._recurred(event)
            case BindingRetired():
                state = self.bindings.get(event.binding_key)
                if state is None or state.retired is not None:
                    raise JournalError("only a scheduled, active binding can be retired")
                state.retired = event.reason
            case BindingReactivated():
                state = self.bindings.get(event.binding_key)
                if state is None or state.retired is None:
                    raise JournalError("only a retired binding can be reactivated")
                state.retired = None
                state.classes = []
            case RunProcessed():
                self._run(event.run_id, "ended").phase = "processed"
                self.processed.append(event.run_id)
            case _:
                assert_never(event)
        self.next_seq += 1

    def _schedule(self, event: RunScheduled) -> None:
        self._need_session(event)
        if event.run_id != run_id_of(event.seq):
            raise JournalError(f"run {event.run_id} is not named after its event {event.seq}")
        if self.retired(event.binding_key) is not None:
            raise JournalError(f"run {event.run_id} schedules a retired binding")
        if self.busy(event.binding_key):
            raise JournalError(f"run {event.run_id} schedules a binding already in flight")
        known = self.bindings.get(event.binding_key)
        if event.attempt != (0 if known is None else known.scheduled) + 1:
            raise JournalError(f"run {event.run_id} is attempt {event.attempt} out of order")
        self.bindings.setdefault(event.binding_key, BindingState()).scheduled += 1
        self.runs[event.run_id] = RunState(
            run_id=event.run_id,
            binding_key=event.binding_key,
            attempt=event.attempt,
            reserved_usd=event.reserved_usd,
            admission_day=event.admission_day,
            scheduled_at=event.at,
        )

    def _end(self, event: RunEnded) -> None:
        run = self._run(event.run_id, "started")
        if run.cleanup == "unresolved":
            raise JournalError(f"run {event.run_id} ends with its cleanup unresolved")
        run.phase = "ended"
        run.status, run.report_status, run.reason_code = (
            event.status,
            event.report_status,
            event.reason_code,
        )
        run.charged_usd, run.charge_basis = event.charged_usd, event.charge_basis
        self.charged_total += event.charged_usd
        day = run.admission_day
        self.charged_by_day[day] = self.charged_on(day) + event.charged_usd
        binding = self.bindings[run.binding_key]
        binding.ended_runs += 1
        binding.classes.append(run_class(event.status, event.reason_code))

    def _checked(self, event: PropertyChecked) -> None:
        self._run(event.run_id, "ended")
        key = (event.run_id, event.scope, event.finding_key)
        if key in self.checks:
            raise JournalError(f"run {event.run_id} checks {event.finding_key} twice")
        if (event.outcome == "violated") != (event.record_path is not None):
            raise JournalError("a check has a record path exactly when it is violated")
        self.checks[key] = CheckState(event.outcome, event.reason, event.record_path)

    def _require_violation(self, run_id: str, scope: CheckScope, key: str, path: Path) -> None:
        self._run(run_id, "ended")
        check = self.checks.get((run_id, scope, key))
        if check is None or check.outcome != "violated" or check.record_path != path:
            raise JournalError(f"run {run_id} reports a finding its checks do not show")
        if self.occurred_in(scope, key, run_id):
            raise JournalError(f"run {run_id} reports one finding twice")

    def _opened(self, event: FindingOpened) -> None:
        if event.finding_id != finding_id_of(event.seq):
            raise JournalError(f"finding {event.finding_id} is not named after event {event.seq}")
        identity = (event.scope, event.finding_key)
        if identity in self.findings:
            raise JournalError(f"finding key {event.finding_key} is opened twice")
        self._require_violation(event.run_id, event.scope, event.finding_key, event.record_path)
        finding = FindingState(event.finding_id, event.scope, event.finding_key)
        finding.occurrences.append((event.run_id, event.record_path))
        self.findings[identity] = finding
        self.finding_ids[event.finding_id] = identity

    def _recurred(self, event: FindingRecurred) -> None:
        identity = self.finding_ids.get(event.finding_id)
        if identity is None:
            raise JournalError(f"finding {event.finding_id} was never opened")
        scope, key = identity
        self._require_violation(event.run_id, scope, key, event.record_path)
        self.findings[identity].occurrences.append((event.run_id, event.record_path))


def fold(events: Iterable[Event]) -> ContinuousState:
    """The state the journal `events` describe; raise `JournalError` on any misfit."""

    state = ContinuousState()
    for event in events:
        state.apply(event)
    return state


def encode(event: Event) -> bytes:
    """The journal line of `event`: its canonical JSON and a newline."""

    return canonical_json_bytes(event.model_dump(mode="json")) + b"\n"


def append(path: Path, event: Event) -> None:
    """Append `event` to the journal at `path` as one line, then sync it.

    A journal created by this call also has its directory synced.
    """

    created = not path.exists()
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        data = encode(event)
        written = os.write(descriptor, data)
        if written != len(data):
            raise OSError(f"wrote {written} of {len(data)} bytes of journal event {event.seq}")
        durable_fsync(descriptor)
    finally:
        os.close(descriptor)
    if created:
        fsync_directory(path.parent)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"the key {key!r} appears twice in one object")
        obj[key] = value
    return obj


def _decode(line: bytes, number: int) -> Event:
    try:
        json.loads(line.decode("utf-8"), object_pairs_hook=_unique_keys)
        return _EVENTS.validate_json(line)
    except (UnicodeDecodeError, ValueError, ValidationError) as error:
        raise JournalError(f"journal line {number} is not a valid event: {error}") from error


def read(path: Path, *, repair: bool) -> tuple[Event, ...]:
    """Every committed event of the journal at `path`, checked by folding them.

    A missing journal has no events. An unterminated final fragment is a
    torn write: with `repair` (only under the service lock) it is truncated
    and the file synced; without, it is ignored. Raise `JournalError` for a
    terminated line that is not a valid event, a sequence gap, or an event
    that does not fit the state before it.
    """

    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return ()
    committed = data.rfind(b"\n") + 1
    if committed < len(data) and repair:
        with path.open("r+b") as handle:
            handle.truncate(committed)
            handle.flush()
            durable_fsync(handle.fileno())
    lines = data[:committed].split(b"\n")[:-1]
    events = tuple(_decode(line, number) for number, line in enumerate(lines, 1))
    fold(events)
    return events


def utc_day(moment: datetime) -> date:
    """The UTC date of `moment`."""

    return moment.astimezone(UTC).date()
