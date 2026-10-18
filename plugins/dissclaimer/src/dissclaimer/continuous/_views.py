"""What `status` and `findings` show, as models built from the state on disk.

Both read `service.json` and fold the journal without the lock, ignoring an
unterminated last line; they never repair or write anything. The text output
is printed from the same models `--json` prints.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel

from aratest.records import RecordFormatError, RecordVersionError, load_record
from dissclaimer.continuous._journal import IN_FLIGHT, ContinuousState
from dissclaimer.continuous._models import (
    BindingKey,
    CampaignLimits,
    CheckScope,
    PlanSummary,
    RetirementReason,
    ServiceConfig,
    StopReason,
)
from dissclaimer.continuous._state_dir import StateDir


class InFlightRun(BaseModel, frozen=True, extra="forbid"):
    """A run that holds a reservation."""

    run_id: str
    claim_id: str
    family_id: str
    phase: str
    reserved_usd: Decimal


class RetiredBinding(BaseModel, frozen=True, extra="forbid"):
    """A binding out of the pool, and why."""

    key: BindingKey
    reason: RetirementReason


class StatusOutput(BaseModel, frozen=True, extra="forbid"):
    """`aratest continuous status`."""

    state_dir: Path
    ara_path: Path
    agent: str
    running: bool
    last_stop: StopReason | None
    limits: CampaignLimits
    jobs: int
    run_usd: Decimal
    charged_usd: Decimal
    reserved_usd: Decimal
    runs_admitted: int
    runs_by_status: dict[str, int]
    in_flight: tuple[InFlightRun, ...]
    cleanup_unresolved: tuple[str, ...]
    cumulative_runs_included: int
    cumulative_runs_excluded: int
    retired: tuple[RetiredBinding, ...]
    plan: PlanSummary
    findings_by_scope: dict[str, int]
    checks_by_outcome: dict[str, int]


class FindingOutput(BaseModel, frozen=True, extra="forbid"):
    """One deduplicated finding, with its first and latest records and how to replay them."""

    finding_id: str
    scope: CheckScope
    finding_key: str
    claim_id: str
    kind: str
    family_id: str
    violated_runs: int
    checked_runs: int
    first_record: Path
    latest_record: Path
    replay_first: str
    replay_latest: str
    supporting_files: tuple[Path, ...]


class FindingsOutput(BaseModel, frozen=True, extra="forbid"):
    """`aratest continuous findings`."""

    state_dir: Path
    findings: tuple[FindingOutput, ...]


def status(state_dir: StateDir, config: ServiceConfig, state: ContinuousState) -> StatusOutput:
    """The campaign's progress, budget, and pool, as the journal says."""

    settings = state.session_settings or config.settings
    processed = [state.runs[run_id] for run_id in state.processed]
    return StatusOutput(
        state_dir=state_dir.root,
        ara_path=config.identity.ara_path,
        agent=config.identity.agent.name,
        running=state_dir.running(),
        last_stop=None if state.last_stop is None else state.last_stop.reason,
        limits=settings.limits,
        jobs=settings.jobs,
        run_usd=config.identity.run.run_usd,
        charged_usd=state.charged_total,
        reserved_usd=state.outstanding_usd,
        runs_admitted=state.admitted,
        runs_by_status=dict(Counter(run.status or run.phase for run in state.runs.values())),
        in_flight=tuple(
            InFlightRun(
                run_id=run.run_id,
                claim_id=run.binding_key.claim_id,
                family_id=run.binding_key.family_id,
                phase=run.phase,
                reserved_usd=run.reserved_usd,
            )
            for run in state.runs_in(*IN_FLIGHT)
        ),
        cleanup_unresolved=tuple(run.run_id for run in state.runs_in("cleanup_unresolved")),
        cumulative_runs_included=sum(1 for run in processed if run.report_status == "complete"),
        cumulative_runs_excluded=sum(1 for run in processed if run.report_status != "complete"),
        retired=tuple(
            RetiredBinding(key=key, reason=history.retired)
            for key, history in state.bindings.items()
            if history.retired is not None
        ),
        plan=config.plan,
        findings_by_scope=dict(Counter(scope for scope, _ in state.findings)),
        checks_by_outcome=dict(Counter(check.outcome for check in state.checks.values())),
    )


def _claim_and_kind(path: Path) -> tuple[str, str]:
    try:
        record = load_record(path)
    except (OSError, RecordFormatError, RecordVersionError):
        return "?", "?"
    declaration = record.checks[0].inputs.declaration
    return declaration.claim_id, declaration.kind


def findings(state_dir: StateDir, state: ContinuousState) -> FindingsOutput:
    """Every finding, oldest first, with its records and the runs' supporting files."""

    shown: list[FindingOutput] = []
    for finding in sorted(state.findings.values(), key=lambda item: item.finding_id):
        first_run, first = finding.occurrences[0]
        _, latest = finding.occurrences[-1]
        first_path = state_dir.root / first
        latest_path = state_dir.root / latest
        claim_id, kind = _claim_and_kind(first_path)
        violated, checked = state.checked_counts(finding.scope, finding.finding_key)
        support = tuple(
            state_dir.run(run_id) / "report.json.support"
            for run_id, _ in finding.occurrences
            if (state_dir.run(run_id) / "report.json.support").is_dir()
        )
        shown.append(
            FindingOutput(
                finding_id=finding.finding_id,
                scope=finding.scope,
                finding_key=finding.finding_key,
                claim_id=claim_id,
                kind=kind,
                family_id=state.runs[first_run].binding_key.family_id,
                violated_runs=violated,
                checked_runs=checked,
                first_record=first_path,
                latest_record=latest_path,
                replay_first=f"aratest replay {first_path}",
                replay_latest=f"aratest replay {latest_path}",
                supporting_files=support,
            )
        )
    return FindingsOutput(state_dir=state_dir.root, findings=tuple(shown))
