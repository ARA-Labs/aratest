"""The `start` session: identity, recovery, and the loop that schedules, settles, and checks runs.

`start` resolves the ARA and the state directory, builds the binding plan,
creates or resumes the campaign (comparing its whole identity), takes the
lock, repairs and folds the journal, recovers interrupted runs, and then
repeats one iteration until a stop condition holds:

1. collect stop requests and signals;
2. cancel runs past their timeout, and kill workers past their grace;
3. settle and process every worker that exited;
4. admit new runs within the budget, run, and binding limits.

Every state change is journaled, and synced, before the service acts on it.
Processing an ended run checks each compatible property on the run's batch,
saves each violation as a replayable record, adds a complete batch to each
property's cumulative accumulator once, journals findings, and closes with
`RunProcessed`. A crash between any two steps neither loses a finding nor
counts one twice.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from importlib import metadata
from pathlib import Path
from types import FrameType
from typing import Any, Final, TypeVar

from pydantic import BaseModel, JsonValue, ValidationError

from aratest.ara import AraArtifact, EvidenceMapError, SpecError
from aratest.claims import (
    Accumulator,
    CaseBatch,
    DeclarationError,
    EntryPointError,
    NoVerdict,
    RelationContractError,
    RelationDigestError,
    RelationRegistry,
    check,
)
from aratest.experiments import (
    AgentRegistry,
    ExperimentReport,
    ExperimentRequest,
    FamilyRegistry,
    ResultFileError,
    UnknownAgent,
    experiment_request,
    read_report,
)
from aratest.persistence import (
    atomic_publish_exclusive,
    canonical_json_bytes,
    fsync_directory,
    sha256_digest,
)
from dissclaimer.continuous import _agents, _executor
from dissclaimer.continuous._bindings import (
    BindingPlan,
    PlannedProperty,
    build_plan,
)
from dissclaimer.continuous._budget import admission, charge
from dissclaimer.continuous._findings import (
    cumulative_record_path,
    outcome_tag,
    owed_events,
    run_record_path,
)
from dissclaimer.continuous._journal import (
    ContinuousState,
    JournalError,
    RunState,
    append,
    read,
    utc_day,
)
from dissclaimer.continuous._models import (
    BindingReactivated,
    BindingRetired,
    CampaignIdentity,
    CampaignLimits,
    CancelCause,
    CancelRequested,
    CheckOutcomeTag,
    CheckScope,
    CleanupConfirmed,
    CleanupUnresolved,
    Event,
    RunAbandoned,
    RunEnded,
    RunProcessed,
    RunScheduled,
    RunSettings,
    RunStarted,
    ServiceConfig,
    ServiceStarted,
    ServiceStopped,
    SessionSettings,
    StopAcknowledged,
    StopReason,
    StopRequest,
    WorkerOutcome,
    WorkerSpec,
    run_id_of,
    utc_now,
)
from dissclaimer.continuous._runs import run_batches, run_status
from dissclaimer.continuous._select import BindingFilter, next_binding, retirement
from dissclaimer.continuous._state_dir import (
    RecordConflict,
    StateDir,
    make_private_directory,
    replace_file,
    write_record_once,
)
from dissclaimer.continuous._worker import OUTCOME_FILE, REQUEST_FILE, WORKER_FILE

OK: Final[int] = 0
"""A normal stop."""
USAGE: Final[int] = 2
"""A usage or configuration error, or a campaign identity that no longer matches."""
ERROR: Final[int] = 3
"""A plugin-load, persistence, or internal error, or a session stopped by an unsafe condition."""

DEFAULT_RUN_TIMEOUT_SECONDS: Final[float] = 21600.0
"""Six hours: the default bound on one worker's whole life."""

REPORT_FILE: Final[str] = "report.json"
_POLL_SECONDS: Final[float] = 1.0
_STOP_EXIT: Final[Mapping[StopReason, int]] = {
    "accounting_failed": ERROR,
    "cleanup_unresolved": ERROR,
    "worker_start_failed": ERROR,
    "identity_changed": USAGE,
}

E = TypeVar("E", bound=BaseModel)


class ServiceExit(Exception):
    """`start` ends before or outside the loop with exit code `code`."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def stop_exit_code(reason: StopReason) -> int:
    """The exit code of a session that stopped for `reason`."""

    return _STOP_EXIT.get(reason, OK)


@dataclass(frozen=True, slots=True)
class StartOptions:
    """The options of `aratest continuous start`; `None` means not given."""

    ara: Path
    state_dir: Path | None = None
    agent: str | None = None
    agent_config: Path | None = None
    run_usd: Decimal | None = None
    run_timeout: float | None = None
    budget_usd: Decimal | None = None
    daily_usd: Decimal | None = None
    max_runs: int | None = None
    until: datetime | None = None
    jobs: int | None = None
    claims: tuple[str, ...] = ()
    families: tuple[str, ...] = ()
    reset_retired: bool = False
    confirm_cleanup: tuple[str, ...] = ()


def first_difference(left: object, right: object, where: str = "") -> str | None:
    """The path of the first place two JSON values differ, or `None` when they are equal."""

    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(set(left) | set(right)):
            if key not in left or key not in right:
                return f"{where}.{key}".lstrip(".")
            found = first_difference(left[key], right[key], f"{where}.{key}")
            if found is not None:
                return found
        return None
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return f"{where.lstrip('.')} (length {len(right)}, now {len(left)})"
        for index, (one, other) in enumerate(zip(left, right, strict=True)):
            found = first_difference(one, other, f"{where}[{index}]")
            if found is not None:
                return found
        return None
    return None if left == right else where.lstrip(".")


def check_settings(settings: SessionSettings, run: RunSettings, now: datetime) -> None:
    """Refuse limits that could never admit a run (exit 2)."""

    limits = settings.limits
    if limits.budget_usd is not None and limits.budget_usd < run.run_usd:
        raise ServiceExit(USAGE, "--budget-usd is smaller than --run-usd: no run could start")
    if limits.daily_usd is not None and limits.daily_usd < run.run_usd:
        raise ServiceExit(USAGE, "--daily-usd is smaller than --run-usd: no run could start")
    if limits.until is not None and limits.until <= now:
        raise ServiceExit(USAGE, "--until is already past")


def _renamed[C: BaseModel](run_id: str, batch: CaseBatch[C]) -> CaseBatch[C]:
    """`batch` with each case renamed `<run_id>/<case_id>`, so runs never collide."""

    cases = tuple(
        type(case)(case_id=f"{run_id}/{case.case_id}", value=case.value) for case in batch.cases
    )
    return type(batch)(schema_ref=batch.schema_ref, cases=cases, coverage=batch.coverage)


@dataclass(slots=True)
class Session:
    """One running `start`: the campaign it serves and everything it holds in memory."""

    state_dir: StateDir
    ara: Path
    config: ServiceConfig
    plan: BindingPlan
    agent_config: dict[str, JsonValue]
    trusted: bool
    state: ContinuousState
    settings: SessionSettings
    say: Callable[[str], None]
    confirm_cleanup: frozenset[str]
    workers: dict[str, _executor.Worker] = field(default_factory=dict)
    accumulators: dict[str, Accumulator[Any]] = field(default_factory=dict)
    stop_reason: StopReason | None = None
    signals: int = 0
    signal_cancelled: bool = False

    @property
    def identity(self) -> CampaignIdentity:
        return self.config.identity

    # Journal.

    def emit(self, event_type: type[E], **fields: Any) -> E:
        """Journal one new event, numbered next, and fold it into the state."""

        event = event_type(seq=self.state.next_seq, at=utc_now(), **fields)
        self.commit(event)  # type: ignore[arg-type]
        return event

    def commit(self, event: Event) -> None:
        """Fold `event` (refusing a misfit before anything is written), then journal it."""

        self.state.apply(event)
        append(self.state_dir.journal, event)

    def stop(self, reason: StopReason) -> None:
        """Stop admitting work for `reason`, unless an equally or more severe reason holds."""

        if self.stop_reason is None or stop_exit_code(reason) > stop_exit_code(self.stop_reason):
            self.stop_reason = reason
            self.say(f"stopping admission: {reason}")

    # Settling and processing.

    def _request(self, run_id: str) -> ExperimentRequest:
        path = self.state_dir.run(run_id) / REQUEST_FILE
        return ExperimentRequest.model_validate_json(path.read_text(encoding="utf-8"))

    def _outcome(self, run_id: str) -> WorkerOutcome | None:
        path = self.state_dir.run(run_id) / OUTCOME_FILE
        try:
            return WorkerOutcome.model_validate_json(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValidationError, UnicodeDecodeError):
            return None

    def settle_cleanup(self, run: RunState) -> bool:
        """Run the cleanup check of an exited run; whether it may now be settled."""

        found, detail = _agents.cleanup(self.trusted, self.state_dir.run(run.run_id))
        if found == "unresolved":
            if run.run_id in self.confirm_cleanup:
                self.emit(CleanupConfirmed, run_id=run.run_id, source="operator")
                return True
            if run.phase == "started":
                self.emit(CleanupUnresolved, run_id=run.run_id, detail=detail)
            self.say(f"run {run.run_id}: cleanup not confirmed ({detail})")
            self.stop("cleanup_unresolved")
            return False
        if found == "confirmed" or run.phase == "cleanup_unresolved":
            self.emit(CleanupConfirmed, run_id=run.run_id, source="recovery")
        return True

    def settle(self, run: RunState, *, recovering: bool) -> None:
        """Journal `RunEnded` for an exited run whose cleanup is settled."""

        run_directory = self.state_dir.run(run.run_id)
        outcome = self._outcome(run.run_id)
        request = self._request(run.run_id)
        report: ExperimentReport | None = None
        detail = "the worker exited without recording an outcome; see its worker.log"
        if outcome is not None and outcome.returned_path == request.output_path:
            detail = ""
            try:
                report = read_report(request.output_path)
            except ResultFileError as error:
                detail = f"report not adopted: {error.detail}"
        elif outcome is not None and outcome.error_type is not None:
            detail = f"{outcome.error_type}: {outcome.error_detail}"
        elif outcome is not None:
            detail = "the agent returned another path than the request's output path"
        status = run_status(
            report_status=None if report is None else report.status,
            cancel_cause=run.cancel_cause,
            worker_finished=outcome is not None,
            recovering=recovering,
        )
        if report is not None and report.reason is not None:
            detail = report.reason.detail
        usage, usage_invalid = _agents.read_usage(run_directory)
        charged, basis = charge(
            trusted=self.trusted,
            run_usd=run.reserved_usd,
            usage=usage,
            usage_invalid=usage_invalid,
            workspace_present=_agents.workspace_present(run_directory),
        )
        started = run.started_at or run.scheduled_at
        self.emit(
            RunEnded,
            run_id=run.run_id,
            status=status,
            report_status=None if report is None else report.status,
            reason_code=None if report is None or report.reason is None else report.reason.code,
            detail=detail,
            charged_usd=charged,
            charge_basis=basis,
            seconds=max(0.0, (utc_now() - started).total_seconds()),
        )
        self.say(f"run {run.run_id} ended: {status}, charged {charged} USD ({basis})")
        if basis == "estimated_accounting_unknown":
            self.stop("accounting_failed")
        elif basis == "measured" and charged > run.reserved_usd:
            self.stop("budget_breach")

    def _owe(
        self,
        run_id: str,
        scope: CheckScope,
        key: str,
        tag: CheckOutcomeTag,
        reason: Any,
        record_path: Path | None,
    ) -> None:
        for event in owed_events(
            self.state,
            run_id=run_id,
            scope=scope,
            key=key,
            outcome=tag,
            reason=reason,
            record_path=record_path,
            seq=self.state.next_seq,
            at=utc_now(),
        ):
            self.commit(event)

    def _check_run(self, run_id: str, prop: PlannedProperty, batch: CaseBatch[Any]) -> None:
        tag: CheckOutcomeTag = "check_error"
        reason = None
        record_path: Path | None = None
        if self.state.check_of(run_id, "run", prop.finding_key) is None:
            try:
                result = check(prop.claim, batch)
            except ValueError as error:
                self.say(f"run {run_id}: {prop.declaration.kind} refused the cases: {error}")
            else:
                tag = outcome_tag(result.outcome)
                reason = result.outcome.reason if isinstance(result.outcome, NoVerdict) else None
                if tag == "violated":
                    record_path = run_record_path(run_id, prop.property_key)
                    write_record_once(result.record, self.state_dir.root / record_path)
        self._owe(run_id, "run", prop.finding_key, tag, reason, record_path)

    def _check_cumulative(self, run_id: str, prop: PlannedProperty, batch: CaseBatch[Any]) -> None:
        current = self.accumulators.get(prop.finding_key) or Accumulator.start(prop.claim)
        try:
            added: Accumulator[Any] | None = current.add(batch)
        except ValueError:
            added = None
        if added is not None:
            self.accumulators[prop.finding_key] = added
        tag: CheckOutcomeTag = "check_error"
        reason = None
        record_path: Path | None = None
        if (
            added is not None
            and self.state.check_of(run_id, "cumulative", prop.finding_key) is None
        ):
            result = added.result()
            tag = outcome_tag(result.outcome)
            reason = result.outcome.reason if isinstance(result.outcome, NoVerdict) else None
            if tag == "violated":
                record_path = cumulative_record_path(prop.finding_key, run_id)
                write_record_once(result.record, self.state_dir.root / record_path)
        self._owe(run_id, "cumulative", prop.finding_key, tag, reason, record_path)

    def process(self, run: RunState) -> None:
        """Check, record, and journal everything an ended run owes, then `RunProcessed`."""

        planned = self.plan.get(run.binding_key)
        if planned is None:
            raise ServiceExit(ERROR, f"run {run.run_id}'s binding is no longer in the plan")
        per_run, cumulative = run_batches(
            self._request(run.run_id).output_path, run.report_status, planned.family.case_model
        )
        if per_run is not None:
            for prop in planned.properties:
                self._check_run(run.run_id, prop, per_run)
        if cumulative is not None:
            renamed = _renamed(run.run_id, cumulative)
            for prop in planned.properties:
                self._check_cumulative(run.run_id, prop, renamed)
        history = self.state.bindings[run.binding_key]
        reason = retirement(history.classes)
        if reason is not None and history.retired is None:
            self.emit(
                BindingRetired,
                binding_key=run.binding_key,
                reason=reason,
                detail=f"after run {run.run_id}",
            )
            self.say(f"binding of claim {run.binding_key.claim_id!r} retired: {reason}")
        self.emit(RunProcessed, run_id=run.run_id)

    def rebuild_accumulators(self) -> None:
        """Re-add every processed complete run's batch, in processing order."""

        for run_id in self.state.processed:
            run = self.state.runs[run_id]
            if run.report_status != "complete":
                continue
            planned = self.plan.get(run.binding_key)
            if planned is None:
                continue
            _, batch = run_batches(
                self._request(run_id).output_path, run.report_status, planned.family.case_model
            )
            if batch is None:
                raise ServiceExit(
                    ERROR, f"processed run {run_id}'s complete report can no longer be read"
                )
            renamed = _renamed(run_id, batch)
            for prop in planned.properties:
                current = self.accumulators.get(prop.finding_key) or Accumulator.start(prop.claim)
                try:
                    self.accumulators[prop.finding_key] = current.add(renamed)
                except ValueError:
                    continue

    # Recovery.

    def recover(self) -> None:
        """Settle and process what an earlier session left in flight."""

        for run in self.state.runs_in("scheduled"):
            self.emit(RunAbandoned, run_id=run.run_id)
        for run in self.state.runs_in("started", "cleanup_unresolved"):
            run_directory = self.state_dir.run(run.run_id)
            if run.phase == "started" and not _executor.lock_free(run_directory):
                self.emit(CancelRequested, run_id=run.run_id, cause="parent_died")
                self._wait_for_worker(run)
            if self.settle_cleanup(run):
                self.settle(run, recovering=True)
        self.rebuild_accumulators()
        for run in self.state.runs_in("ended"):
            self.process(run)

    def _wait_for_worker(self, run: RunState) -> None:
        run_directory = self.state_dir.run(run.run_id)
        deadline = time.monotonic() + _agents.CANCEL_GRACE_SECONDS
        self.say(f"run {run.run_id}: an earlier worker still runs; waiting for it to stop")
        while not _executor.lock_free(run_directory):
            if time.monotonic() >= deadline:
                if run.pid is not None:
                    _executor.signal_group(run.pid, signal.SIGKILL)
                deadline = time.monotonic() + _agents.CANCEL_GRACE_SECONDS
            time.sleep(_POLL_SECONDS)

    # The loop.

    def _signal(self, signum: int, frame: FrameType | None) -> None:
        self.signals += 1

    def _cancel(self, run_id: str, cause: CancelCause) -> None:
        worker = self.workers.get(run_id)
        run = self.state.runs[run_id]
        if worker is None or run.phase != "started":
            return
        if worker.kill_at is None:
            self.emit(CancelRequested, run_id=run_id, cause=cause)
            _executor.signal_group(worker.pid, signal.SIGTERM)
            worker.kill_at = time.monotonic() + _agents.CANCEL_GRACE_SECONDS

    def _collect(self) -> None:
        stop_directory = self.state_dir.stop
        if stop_directory.is_dir():
            for path in sorted(stop_directory.iterdir()):
                if path.suffix != ".json":
                    continue
                try:
                    request = StopRequest.model_validate_json(path.read_text(encoding="utf-8"))
                except (ValidationError, OSError, UnicodeDecodeError):
                    self.say(f"ignoring an unreadable stop request {path.name}")
                    path.unlink(missing_ok=True)
                    continue
                if request.session_seq == self.state.session_seq:
                    if request.nonce not in self.state.acknowledged:
                        self.emit(StopAcknowledged, nonce=request.nonce, now=request.now)
                    self.stop("stop_requested")
                    if request.now:
                        for run_id in list(self.workers):
                            self._cancel(run_id, "stop_now")
                if request.session_seq <= (self.state.session_seq or 0):
                    path.unlink(missing_ok=True)
        if self.signals >= 1:
            self.stop("signal")
        if self.signals >= 2 and not self.signal_cancelled:
            self.signal_cancelled = True
            for run_id in list(self.workers):
                self._cancel(run_id, "signal")

    def _timeouts(self) -> None:
        now = time.monotonic()
        timeout = self.identity.run.run_timeout_seconds
        for run_id, worker in list(self.workers.items()):
            if worker.kill_at is None and now - worker.started > timeout:
                self._cancel(run_id, "timeout")
            elif worker.kill_at is not None and now > worker.kill_at:
                _executor.signal_group(worker.pid, signal.SIGKILL)
                worker.kill_at = float("inf")

    def _finish(self) -> None:
        for run_id, worker in list(self.workers.items()):
            if not _executor.exited(worker):
                continue
            del self.workers[run_id]
            run = self.state.runs[run_id]
            if self.settle_cleanup(run):
                self.settle(run, recovering=False)
                self.process(self.state.runs[run_id])

    def _admit(self) -> None:
        limits = self.settings.limits
        filters = BindingFilter(self.settings.claims, self.settings.families)
        keys = [planned.key for planned in self.plan.runnable]
        run_usd = self.identity.run.run_usd
        while len(self.workers) < self.settings.jobs and self.stop_reason is None:
            now = utc_now()
            if limits.until is not None and now >= limits.until:
                self.stop("deadline")
                return
            if limits.max_runs is not None and self.state.admitted >= limits.max_runs:
                self.stop("max_runs")
                return
            if not [key for key in keys if filters.admits(key) and self.state.retired(key) is None]:
                self.stop("no_eligible_binding")
                return
            key = next_binding(self.state, keys, filters)
            if key is None:
                return
            decision = admission(self.state, limits, run_usd, utc_day(now))
            if decision == "stop_budget":
                self.stop("budget_exhausted")
                return
            if decision != "start":
                return
            if not self._unchanged():
                self.stop("identity_changed")
                return
            self._schedule(key)

    def _unchanged(self) -> bool:
        try:
            return AraArtifact.load(self.ara).revision == self.identity.ara_revision
        except (SpecError, EvidenceMapError, OSError, ValueError):
            return False

    def _schedule(self, key: Any) -> None:
        planned = self.plan.get(key)
        assert planned is not None
        seq = self.state.next_seq
        run_id = run_id_of(seq)
        run_directory = self.state_dir.run(run_id)
        make_private_directory(self.state_dir.runs)
        run_directory.mkdir(mode=0o700)
        fsync_directory(self.state_dir.runs)
        request = experiment_request(
            planned.family,
            planned.binding,
            ara_path=self.ara,
            output_path=run_directory / REPORT_FILE,
        )
        claim_id = planned.key.claim_id
        request = request.model_copy(
            update={
                "task": (
                    f"{request.task}\n\nClaim: {claim_id}. Its statement is in "
                    f"logic/claims.md, and its declaration, with any notes for this "
                    f"experiment, is in aratest/spec.yaml.\n\nRun identifier: {run_id}."
                )
            }
        )
        atomic_publish_exclusive(
            run_directory / REQUEST_FILE, request.model_dump_json(indent=2).encode("utf-8")
        )
        spec = WorkerSpec(
            run_id=run_id,
            agent=self.identity.agent,
            request_path=run_directory / REQUEST_FILE,
            config_path=self.state_dir.agent_config,
        )
        atomic_publish_exclusive(
            run_directory / WORKER_FILE, spec.model_dump_json(indent=2).encode("utf-8")
        )
        history = self.state.bindings.get(key)
        self.emit(
            RunScheduled,
            run_id=run_id,
            binding_key=key,
            attempt=1 if history is None else history.scheduled + 1,
            reserved_usd=self.identity.run.run_usd,
            admission_day=utc_day(utc_now()),
        )
        worker = _executor.launch(run_id, run_directory)
        if worker is None:
            self.emit(RunAbandoned, run_id=run_id)
            self.say(f"run {run_id}: the worker exited before it was ready; see its worker.log")
            self.stop("worker_start_failed")
            return
        self.emit(RunStarted, run_id=run_id, pid=worker.pid)
        _executor.release(worker)
        self.workers[run_id] = worker
        self.say(
            f"run {run_id} started: claim {key.claim_id!r}, family {key.family_id!r} "
            f"(worker {worker.pid})"
        )

    def loop(self) -> int:
        """Run until a stop condition holds and nothing is in flight; the exit code."""

        previous = {
            signum: signal.signal(signum, self._signal)
            for signum in (signal.SIGINT, signal.SIGTERM)
        }
        try:
            while True:
                self._collect()
                self._timeouts()
                self._finish()
                if self.stop_reason is None:
                    self._admit()
                if self.stop_reason is not None and not self.workers:
                    self.emit(ServiceStopped, reason=self.stop_reason)
                    self.say(f"stopped: {self.stop_reason}")
                    return stop_exit_code(self.stop_reason)
                time.sleep(_POLL_SECONDS)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)


def _load_artifact(ara: Path) -> AraArtifact:
    try:
        return AraArtifact.load(ara)
    except (SpecError, EvidenceMapError) as error:
        raise ServiceExit(USAGE, f"cannot read the ARA: {error}") from error


def _plan(artifact: AraArtifact) -> BindingPlan:
    try:
        return build_plan(
            artifact, families=FamilyRegistry.default(), relations=RelationRegistry.default()
        )
    except DeclarationError as error:
        raise ServiceExit(USAGE, str(error)) from error
    except (EntryPointError, RelationDigestError, RelationContractError) as error:
        raise ServiceExit(ERROR, f"a relation or family could not be loaded: {error}") from error


def campaign_identity(
    ara: Path,
    artifact: AraArtifact,
    plan: BindingPlan,
    agent: Any,
    run: RunSettings,
) -> CampaignIdentity:
    spec_path = ara / "aratest" / "spec.yaml"
    return CampaignIdentity(
        ara_path=ara,
        ara_revision=artifact.revision,
        spec_sha256=sha256_digest(spec_path.read_bytes()),
        agent=agent,
        run=run,
        aratest_version=metadata.version("aratest"),
        dissclaimer_version=metadata.version("dissclaimer"),
        relations=plan.relations,
        families=plan.families,
        bindings=plan.keys,
    )


def _settings(options: StartOptions, previous: SessionSettings | None) -> SessionSettings:
    old = previous.limits if previous is not None else CampaignLimits()
    try:
        return SessionSettings(
            limits=CampaignLimits(
                budget_usd=options.budget_usd if options.budget_usd is not None else old.budget_usd,
                daily_usd=options.daily_usd if options.daily_usd is not None else old.daily_usd,
                max_runs=options.max_runs if options.max_runs is not None else old.max_runs,
                until=options.until if options.until is not None else old.until,
            ),
            jobs=options.jobs or (previous.jobs if previous is not None else 1),
            claims=options.claims or (previous.claims if previous is not None else ()),
            families=options.families or (previous.families if previous is not None else ()),
        )
    except ValidationError as error:
        raise ServiceExit(USAGE, f"invalid settings: {error}") from error


def _agent_ref(name: str) -> Any:
    try:
        return AgentRegistry.default().ref(name)
    except UnknownAgent as error:
        raise ServiceExit(USAGE, str(error)) from error
    except EntryPointError as error:
        raise ServiceExit(ERROR, str(error)) from error


def _confirm_agent(name: str, config: Mapping[str, JsonValue]) -> None:
    """Build the agent once in the parent, so a refused configuration fails before any run."""

    try:
        factory = AgentRegistry.default().factory(name)
    except EntryPointError as error:
        raise ServiceExit(ERROR, f"agent {name!r} could not be loaded: {error}") from error
    try:
        _agents.build(factory, config)
    except _agents.AgentSetupError as error:
        raise ServiceExit(USAGE, str(error)) from error


def _new_campaign(
    options: StartOptions, state_dir: StateDir, ara: Path, artifact: AraArtifact, plan: BindingPlan
) -> tuple[ServiceConfig, dict[str, JsonValue]]:
    if options.agent is None or options.run_usd is None:
        raise ServiceExit(USAGE, "a new campaign needs --agent and --run-usd")
    if options.budget_usd is None and options.max_runs is None and options.until is None:
        raise ServiceExit(
            USAGE, "a new campaign needs at least one of --budget-usd, --max-runs, or --until"
        )
    try:
        run = RunSettings(
            run_usd=options.run_usd,
            run_timeout_seconds=options.run_timeout or DEFAULT_RUN_TIMEOUT_SECONDS,
        )
    except ValidationError as error:
        raise ServiceExit(USAGE, f"invalid run settings: {error}") from error
    ref = _agent_ref(options.agent)
    mapping = {} if options.agent_config is None else _read_config(options.agent_config)
    config = _snapshot(ref, mapping, run)
    _confirm_agent(options.agent, config)
    settings = _settings(options, None)
    check_settings(settings, run, utc_now())
    filters = BindingFilter(settings.claims, settings.families)
    if not [planned for planned in plan.runnable if filters.admits(planned.key)]:
        reasons = "; ".join(
            f"{item.key.claim_id}/{item.key.family_id}: {item.reason}"
            for item in plan.summary.unschedulable
        )
        raise ServiceExit(
            USAGE,
            "nothing to schedule: no claim lists a runnable family binding"
            + (" matching the filters" if settings.claims or settings.families else "")
            + (f" ({reasons})" if reasons else ""),
        )
    identity = campaign_identity(
        ara, artifact, plan, _agents.identity(options.agent, ref, config), run
    )
    service = ServiceConfig(identity=identity, settings=settings, plan=plan.summary)
    atomic_publish_exclusive(state_dir.agent_config, canonical_json_bytes(config))
    replace_file(state_dir.service, service.model_dump_json(indent=2).encode("utf-8"))
    return service, config


def _read_config(path: Path) -> dict[str, object]:
    try:
        return _agents.read_config_file(path)
    except _agents.AgentSetupError as error:
        raise ServiceExit(USAGE, str(error)) from error


def _snapshot(ref: Any, mapping: Mapping[str, object], run: RunSettings) -> dict[str, JsonValue]:
    try:
        return _agents.snapshot(ref, mapping, run)
    except _agents.AgentSetupError as error:
        raise ServiceExit(USAGE, str(error)) from error


def _resumed_campaign(
    options: StartOptions,
    state_dir: StateDir,
    ara: Path,
    artifact: AraArtifact,
    plan: BindingPlan,
    previous: SessionSettings | None,
) -> tuple[ServiceConfig, dict[str, JsonValue]]:
    try:
        stored = ServiceConfig.model_validate_json(state_dir.service.read_text(encoding="utf-8"))
        config: dict[str, JsonValue] = canonical_config(
            state_dir.agent_config.read_text(encoding="utf-8")
        )
    except (OSError, ValidationError, ValueError) as error:
        raise ServiceExit(ERROR, f"the campaign state cannot be read: {error}") from error
    identity = stored.identity
    if options.agent is not None and options.agent != identity.agent.name:
        raise ServiceExit(USAGE, f"campaign identity differs at agent.name ({options.agent!r})")
    if options.run_usd is not None and options.run_usd != identity.run.run_usd:
        raise ServiceExit(USAGE, "campaign identity differs at run.run_usd")
    if options.run_timeout is not None and options.run_timeout != identity.run.run_timeout_seconds:
        raise ServiceExit(USAGE, "campaign identity differs at run.run_timeout_seconds")
    ref = _agent_ref(identity.agent.name)
    if options.agent_config is not None:
        given = _snapshot(ref, _read_config(options.agent_config), identity.run)
        if _agents.config_digest(given) != identity.agent.config_sha256:
            raise ServiceExit(USAGE, "campaign identity differs at agent.config_sha256")
    current = campaign_identity(
        ara, artifact, plan, _agents.identity(identity.agent.name, ref, config), identity.run
    )
    difference = first_difference(current.model_dump(mode="json"), identity.model_dump(mode="json"))
    if difference is not None:
        raise ServiceExit(
            USAGE,
            f"campaign identity differs at {difference}; a changed ARA, agent, or code "
            "needs a new state directory",
        )
    _confirm_agent(identity.agent.name, config)
    settings = _settings(options, previous if previous is not None else stored.settings)
    check_settings(settings, identity.run, utc_now())
    service = ServiceConfig(identity=identity, settings=settings, plan=plan.summary)
    replace_file(state_dir.service, service.model_dump_json(indent=2).encode("utf-8"))
    return service, config


def canonical_config(text: str) -> dict[str, JsonValue]:
    """The configuration snapshot stored in `agent-config.json`."""

    loaded = json.loads(text)
    if not isinstance(loaded, dict):
        raise ValueError("agent-config.json is not a JSON object")
    return loaded


def _check_paths(ara: Path, state_dir: StateDir) -> None:
    if not ara.is_dir():
        raise ServiceExit(USAGE, f"{ara} is not a directory")
    root = state_dir.root
    if root.is_relative_to(ara) or ara.is_relative_to(root):
        raise ServiceExit(USAGE, "the state directory and the ARA must not contain each other")
    if not (ara / "aratest" / "spec.yaml").is_file():
        raise ServiceExit(
            USAGE, f"{ara} has no aratest/spec.yaml: nothing declares properties or families"
        )


def _check_filters(options: StartOptions, artifact: AraArtifact) -> None:
    claims = {claim.claim_id for claim in artifact.spec.claims}
    families = {binding.family_id for claim in artifact.spec.claims for binding in claim.families}
    unknown_claims = sorted(set(options.claims) - claims)
    unknown_families = sorted(set(options.families) - families)
    if unknown_claims:
        raise ServiceExit(
            USAGE, f"--claim names claims the spec does not declare: {unknown_claims}"
        )
    if unknown_families:
        raise ServiceExit(USAGE, f"--family names families no claim lists: {unknown_families}")


def _check_confirmations(confirm: Sequence[str], state: ContinuousState) -> None:
    for run_id in confirm:
        run = state.runs.get(run_id)
        if run is None or run.phase not in ("started", "cleanup_unresolved"):
            raise ServiceExit(
                USAGE, f"--confirm-cleanup {run_id}: no run of that ID awaits cleanup"
            )


def start(options: StartOptions, say: Callable[[str], None]) -> int:
    """Run `aratest continuous start` in the foreground; return its exit code.

    Raise `ServiceExit` for a refusal before or outside the loop.
    """

    ara = options.ara.resolve()
    state_dir = StateDir.locate(options.state_dir, ara)
    assert state_dir is not None
    _check_paths(ara, state_dir)
    artifact = _load_artifact(ara)
    _check_filters(options, artifact)
    plan = _plan(artifact)
    for warning in plan.warnings:
        say(f"warning: {warning}")
    for claim_id in plan.summary.claims_without_families:
        say(f"claim {claim_id!r} lists no families; check it with `aratest test`")

    make_private_directory(state_dir.root)
    lock = os.open(state_dir.lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ServiceExit(USAGE, f"already running: {state_dir.root} is locked") from None
        try:
            events = read(state_dir.journal, repair=True)
        except JournalError as error:
            raise ServiceExit(ERROR, f"the journal is corrupt: {error}") from error
        state = ContinuousState()
        for event in events:
            state.apply(event)
        _check_confirmations(options.confirm_cleanup, state)
        if state_dir.exists():
            service, config = _resumed_campaign(
                options, state_dir, ara, artifact, plan, state.session_settings
            )
        else:
            if events:
                raise ServiceExit(ERROR, f"{state_dir.journal} exists without service.json")
            service, config = _new_campaign(options, state_dir, ara, artifact, plan)
        ref = _agent_ref(service.identity.agent.name)
        session = Session(
            state_dir=state_dir,
            ara=ara,
            config=service,
            plan=plan,
            agent_config=config,
            trusted=_agents.is_trusted(ref),
            state=state,
            settings=service.settings,
            say=say,
            confirm_cleanup=frozenset(options.confirm_cleanup),
        )
        session.emit(ServiceStarted, settings=service.settings, pid=os.getpid())
        try:
            session.recover()
            if session.state.runs_in("cleanup_unresolved"):
                session.stop("cleanup_unresolved")
            if options.reset_retired:
                filters = BindingFilter(service.settings.claims, service.settings.families)
                for key, history in list(session.state.bindings.items()):
                    if history.retired is not None and filters.admits(key):
                        session.emit(BindingReactivated, binding_key=key)
            return session.loop()
        except RecordConflict as error:
            raise ServiceExit(ERROR, str(error)) from error
    finally:
        os.close(lock)


__all__ = [
    "ERROR",
    "OK",
    "USAGE",
    "ServiceExit",
    "StartOptions",
    "start",
    "stop_exit_code",
]
