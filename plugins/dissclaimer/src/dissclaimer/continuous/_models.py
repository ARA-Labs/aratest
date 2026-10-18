"""The continuous service's data: keys, campaign identity, settings, journal events, and files.

Every model is frozen and refuses unknown fields. Money is a finite,
nonnegative `Decimal` in USD; times are aware UTC datetimes; days are UTC
dates. Run and finding IDs are a letter followed by the ten-digit sequence
number of the journal event that created them, so they sort in creation
order and never contain a path separator.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    StrictStr,
)

from aratest.claims import NoVerdictReason, RelationIdentity
from aratest.experiments import GenerationReasonCode, GenerationStatus
from aratest.persistence import canonical_json_bytes, sha256_digest

_HEX_DIGITS: Final[frozenset[str]] = frozenset("0123456789abcdef")
_DECIMAL_DIGITS: Final[frozenset[str]] = frozenset("0123456789")
_SHA256_LENGTH: Final[int] = 64
_ID_DIGITS: Final[int] = 10


def _nonblank(value: str) -> str:
    if value.strip() == "":
        raise ValueError("must not be blank")
    return value


def _sha256(value: str) -> str:
    if len(value) != _SHA256_LENGTH or not set(value) <= _HEX_DIGITS:
        raise ValueError("must be a SHA-256 digest: 64 lowercase hexadecimal digits")
    return value


def _sequence_id(letter: str) -> AfterValidator:
    def check(value: str) -> str:
        digits = value[1:]
        if value[:1] != letter or len(digits) != _ID_DIGITS or not set(digits) <= _DECIMAL_DIGITS:
            raise ValueError(f"must be {letter!r} followed by {_ID_DIGITS} decimal digits")
        return value

    return AfterValidator(check)


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


type NonEmptyText = Annotated[StrictStr, AfterValidator(_nonblank)]
type Sha256 = Annotated[StrictStr, AfterValidator(_sha256)]
type RunId = Annotated[StrictStr, _sequence_id("r")]
"""`r` followed by the ten-digit sequence number of the run's `RunScheduled` event."""
type FindingId = Annotated[StrictStr, _sequence_id("f")]
"""`f` followed by the ten-digit sequence number of the finding's `FindingOpened` event."""
type UtcDatetime = Annotated[AwareDatetime, AfterValidator(_utc)]
type Usd = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
"""A finite, nonnegative amount of US dollars."""
type PositiveUsd = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
"""A finite, positive amount of US dollars."""


def run_id_of(seq: int) -> str:
    """The run ID of the run whose `RunScheduled` event has sequence number `seq`."""

    return f"r{seq:0{_ID_DIGITS}d}"


def finding_id_of(seq: int) -> str:
    """The finding ID of the finding whose `FindingOpened` event has sequence number `seq`."""

    return f"f{seq:0{_ID_DIGITS}d}"


def json_digest(value: object) -> str:
    """The SHA-256 of `value`'s canonical JSON encoding."""

    return sha256_digest(canonical_json_bytes(value))


RunStatus = Literal[
    "complete",
    "incomplete",
    "failed",
    "declined",
    "adapter_error",
    "timeout",
    "cancelled",
    "interrupted",
]
"""How a run ended, as the service settles it."""

ChargeBasis = Literal[
    "measured",
    "subscription",
    "not_started",
    "estimated_untrusted_agent",
    "estimated_accounting_unknown",
]
"""Why a run was charged what it was: trusted measurement, a subscription with no per-run bill,
nothing started, or the reservation."""

CancelCause = Literal["stop_now", "signal", "timeout", "parent_died"]
"""Why the service asked a running worker to cancel."""

StopReason = Literal[
    "budget_exhausted",
    "max_runs",
    "deadline",
    "stop_requested",
    "signal",
    "no_eligible_binding",
    "budget_breach",
    "accounting_failed",
    "cleanup_unresolved",
    "identity_changed",
    "worker_start_failed",
]
"""Why a session stopped admitting work and ended."""

RetirementReason = Literal["declined", "environment", "repeated_failure"]
"""Why a binding left the pool of schedulable bindings."""

RunClass = Literal["success", "declined", "environment", "failure", "neutral"]
"""How an ended run counts toward its binding's retirement."""

CheckScope = Literal["run", "cumulative"]
"""Whether a property was checked on one run's batch or on the cumulative batch after it."""

CheckOutcomeTag = Literal["holds", "violated", "inconclusive", "no_verdict", "check_error"]
"""A property check's outcome; `check_error` is a relation that refused the cases."""

CleanupSource = Literal["recovery", "operator"]
"""Who settled a run's external cleanup: the agent's recovery, or the operator."""


class BindingKey(BaseModel, frozen=True, extra="forbid"):
    """One family binding of one claim, bound to its validated parameters by digest."""

    claim_id: NonEmptyText
    family_id: NonEmptyText
    family_version: NonEmptyText
    params_digest: Sha256

    @property
    def digest(self) -> str:
        """The SHA-256 of this key's canonical JSON."""

        return json_digest(self.model_dump(mode="json"))


class AgentIdentity(BaseModel, frozen=True, extra="forbid"):
    """Which installed agent runs the campaign, and with which configuration snapshot."""

    name: NonEmptyText
    entry_point: NonEmptyText
    distribution: NonEmptyText
    distribution_version: NonEmptyText
    config_sha256: Sha256


class FamilyIdentity(BaseModel, frozen=True, extra="forbid"):
    """One experiment family the campaign schedules, with a digest of its descriptor."""

    family_id: NonEmptyText
    version: NonEmptyText
    descriptor_sha256: Sha256


class RunSettings(BaseModel, frozen=True, extra="forbid"):
    """The per-run limits every run of a campaign gets."""

    run_usd: PositiveUsd
    run_timeout_seconds: PositiveFloat


class CampaignIdentity(BaseModel, frozen=True, extra="forbid"):
    """Everything a resumed campaign must still match: the ARA, the agent, and the code."""

    ara_path: Path
    ara_revision: NonEmptyText
    spec_sha256: Sha256
    agent: AgentIdentity
    run: RunSettings
    aratest_version: NonEmptyText
    dissclaimer_version: NonEmptyText
    relations: tuple[RelationIdentity, ...]
    families: tuple[FamilyIdentity, ...]
    bindings: tuple[BindingKey, ...]


class CampaignLimits(BaseModel, frozen=True, extra="forbid"):
    """The campaign-wide limits; `None` means no limit of that kind."""

    budget_usd: PositiveUsd | None = None
    daily_usd: PositiveUsd | None = None
    max_runs: PositiveInt | None = None
    until: UtcDatetime | None = None


class SessionSettings(BaseModel, frozen=True, extra="forbid"):
    """What may change between sessions: limits, concurrency, and the binding filters."""

    limits: CampaignLimits
    jobs: PositiveInt = 1
    claims: tuple[NonEmptyText, ...] = ()
    families: tuple[NonEmptyText, ...] = ()


class UnschedulableBinding(BaseModel, frozen=True, extra="forbid"):
    """A family binding the service cannot run, and why."""

    key: BindingKey
    reason: NonEmptyText


class SkippedProperty(BaseModel, frozen=True, extra="forbid"):
    """A declared property a family binding's cases are not checked against, and why."""

    key: BindingKey
    claim_id: NonEmptyText
    kind: NonEmptyText
    reason: Literal["incompatible", "not_checkable", "duplicate"]
    detail: NonEmptyText


class PlanSummary(BaseModel, frozen=True, extra="forbid"):
    """What the binding plan could not schedule or check, for `status`."""

    unschedulable: tuple[UnschedulableBinding, ...] = ()
    skipped: tuple[SkippedProperty, ...] = ()
    claims_without_families: tuple[NonEmptyText, ...] = ()


class ServiceConfig(BaseModel, frozen=True, extra="forbid"):
    """`service.json`: the campaign identity, the latest settings, and the plan summary."""

    format_version: Literal["1"] = "1"
    identity: CampaignIdentity
    settings: SessionSettings
    plan: PlanSummary


class StopRequest(BaseModel, frozen=True, extra="forbid"):
    """One `stop` call for one session; `now` also cancels runs in flight."""

    nonce: Sha256
    session_seq: NonNegativeInt
    now: bool
    requested_at: UtcDatetime


class WorkerSpec(BaseModel, frozen=True, extra="forbid"):
    """`worker.json`: what the worker of one run builds and runs."""

    run_id: RunId
    agent: AgentIdentity
    request_path: Path
    config_path: Path


class WorkerOutcome(BaseModel, frozen=True, extra="forbid"):
    """`outcome.json`: what the agent's `run` returned, or the exception it raised."""

    run_id: RunId
    returned_path: Path | None
    error_type: str | None = None
    error_detail: str = ""
    cancel_requested: bool


class _Event(BaseModel, frozen=True, extra="forbid"):
    seq: NonNegativeInt
    at: UtcDatetime


class ServiceStarted(_Event, frozen=True, extra="forbid"):
    """A `start` took the lock and began a session with these settings."""

    event: Literal["service_started"] = "service_started"
    settings: SessionSettings
    pid: PositiveInt


class ServiceStopped(_Event, frozen=True, extra="forbid"):
    """The session drained and ended."""

    event: Literal["service_stopped"] = "service_stopped"
    reason: StopReason


class StopAcknowledged(_Event, frozen=True, extra="forbid"):
    """The session accepted `stop/<nonce>.json`."""

    event: Literal["stop_acknowledged"] = "stop_acknowledged"
    nonce: Sha256
    now: bool


class RunScheduled(_Event, frozen=True, extra="forbid"):
    """A reservation is held; the run's `worker.json` and `request.json` are durable."""

    event: Literal["run_scheduled"] = "run_scheduled"
    run_id: RunId
    binding_key: BindingKey
    attempt: PositiveInt
    reserved_usd: PositiveUsd
    admission_day: date


class RunAbandoned(_Event, frozen=True, extra="forbid"):
    """The run never started; its reservation is released."""

    event: Literal["run_abandoned"] = "run_abandoned"
    run_id: RunId


class RunStarted(_Event, frozen=True, extra="forbid"):
    """The worker exists and holds its lock; its start handshake is about to be released."""

    event: Literal["run_started"] = "run_started"
    run_id: RunId
    pid: PositiveInt


class CancelRequested(_Event, frozen=True, extra="forbid"):
    """The service is about to signal the run's worker to cancel."""

    event: Literal["cancel_requested"] = "cancel_requested"
    run_id: RunId
    cause: CancelCause


class CleanupUnresolved(_Event, frozen=True, extra="forbid"):
    """The worker is gone, but the agent's external work may remain."""

    event: Literal["cleanup_unresolved"] = "cleanup_unresolved"
    run_id: RunId
    detail: str


class CleanupConfirmed(_Event, frozen=True, extra="forbid"):
    """The run's external cleanup is settled."""

    event: Literal["cleanup_confirmed"] = "cleanup_confirmed"
    run_id: RunId
    source: CleanupSource


class RunEnded(_Event, frozen=True, extra="forbid"):
    """The run is settled: its charge replaces its reservation.

    `report_status` and `reason_code` are the adopted report's, or `None`
    when no report was adopted.
    """

    event: Literal["run_ended"] = "run_ended"
    run_id: RunId
    status: RunStatus
    report_status: GenerationStatus | None
    reason_code: GenerationReasonCode | None
    detail: str
    charged_usd: Usd
    charge_basis: ChargeBasis
    seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]


class PropertyChecked(_Event, frozen=True, extra="forbid"):
    """One property checked on a run's batch, or on the cumulative batch after it.

    `record_path` is relative to the state directory and set exactly when
    the outcome is `violated`.
    """

    event: Literal["property_checked"] = "property_checked"
    run_id: RunId
    scope: CheckScope
    finding_key: Sha256
    outcome: CheckOutcomeTag
    reason: NoVerdictReason | None = None
    record_path: Path | None = None


class FindingOpened(_Event, frozen=True, extra="forbid"):
    """The first violation of a finding key in a scope."""

    event: Literal["finding_opened"] = "finding_opened"
    finding_id: FindingId
    finding_key: Sha256
    scope: CheckScope
    run_id: RunId
    record_path: Path


class FindingRecurred(_Event, frozen=True, extra="forbid"):
    """A later violation of an open finding."""

    event: Literal["finding_recurred"] = "finding_recurred"
    finding_id: FindingId
    run_id: RunId
    record_path: Path


class BindingRetired(_Event, frozen=True, extra="forbid"):
    """The binding leaves the pool of schedulable bindings."""

    event: Literal["binding_retired"] = "binding_retired"
    binding_key: BindingKey
    reason: RetirementReason
    detail: str = ""


class BindingReactivated(_Event, frozen=True, extra="forbid"):
    """`--reset-retired` returned the binding to the pool; its failure counts restart."""

    event: Literal["binding_reactivated"] = "binding_reactivated"
    binding_key: BindingKey


class RunProcessed(_Event, frozen=True, extra="forbid"):
    """Every check, record, and finding of the run is durable."""

    event: Literal["run_processed"] = "run_processed"
    run_id: RunId


type Event = Annotated[
    ServiceStarted
    | ServiceStopped
    | StopAcknowledged
    | RunScheduled
    | RunAbandoned
    | RunStarted
    | CancelRequested
    | CleanupUnresolved
    | CleanupConfirmed
    | RunEnded
    | PropertyChecked
    | FindingOpened
    | FindingRecurred
    | BindingRetired
    | BindingReactivated
    | RunProcessed,
    Field(discriminator="event"),
]
"""One line of `journal.jsonl`."""


def utc_now() -> datetime:
    """The current time, aware and in UTC."""

    return datetime.now(UTC)
