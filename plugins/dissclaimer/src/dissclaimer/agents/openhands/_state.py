"""Host-only run state: the workspace identity and the measured usage.

Both files sit in the run directory, beside the report, outside the support
tree the model's files go into. Only trusted host code writes them; nothing
is copied from the model's output. `workspace.json` is rewritten atomically
as the container starts, runs, and is removed, so a parent process can
recover cleanup after this one is interrupted. It also carries the event
export's record (see `EventLogRecord`): written as the export is staged,
before the container is removed, and updated once publication is known.
`usage.json` is published once, exclusively, and keeps the measured cost
including any overshoot, or says the cost is unknown.

`format_version` stays `"1"`: this reader accepts records without
`event_log`, but older readers refuse records that hold it, so a run
directory written by this release must be recovered with this release or a
newer compatible one.
"""

from __future__ import annotations

import math
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, Field, model_validator

from aratest.persistence import atomic_publish_exclusive, durable_fsync, fsync_directory
from dissclaimer.agents.openhands import _docker
from dissclaimer.agents.openhands._config import BillingMode
from dissclaimer.agents.openhands._events import EventLogRecord
from dissclaimer.agents.openhands._finalize import StopKind

USAGE_FILE: Final[str] = "usage.json"
"""The reserved host-only usage file in the run directory."""

WORKSPACE_FILE: Final[str] = "workspace.json"
"""The reserved host-only workspace-identity file in the run directory."""

RESERVED_NAMES: Final[frozenset[str]] = frozenset({USAGE_FILE, WORKSPACE_FILE})

WorkspacePhase = Literal["starting", "running", "removed", "unresolved"]
"""Where the container is: being started (ID not yet known), running, confirmed removed,
or in an unknown state that needs reconciliation before anything is dispatched again."""

UsageAccounting = Literal["measured", "subscription", "unknown"]
"""The published accounting basis; unknown usage has not settled."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class WorkspaceRecord(BaseModel, frozen=True, extra="forbid"):
    """The container this run started, as far as the host knows it.

    `event_log` is the event export's record, or `None` when no conversation
    existed to export from. `staged` there means the file was prepared before
    teardown, not that it reached the support directory: a crash between
    publication and the record's update can leave `staged` behind a
    published file, so publication is never inferred from `phase`.

    `confirmation_policy` is `never_confirm` only after explicit remote policy
    configuration and readback; `None` means no effective policy was verified.
    """

    format_version: Literal["1"] = "1"
    phase: WorkspacePhase
    container_id: str | None
    image: str
    updated_at: str = Field(default_factory=_now)
    detail: str = ""
    event_log: EventLogRecord | None = None
    confirmation_policy: Literal["never_confirm"] | None = None
    container_name: str | None = None

    @model_validator(mode="after")
    def _identity(self) -> Self:
        if self.container_id is not None and not _docker.is_container_id(self.container_id):
            raise ValueError("container_id must be a full Docker container ID")
        if self.container_name is not None and not _docker.is_container_name(self.container_name):
            raise ValueError("container_name must identify a generated owned launch")
        if self.phase == "running" and self.container_id is None:
            raise ValueError("a running workspace has a container ID")
        return self


class UsageRecord(BaseModel, frozen=True, extra="forbid"):
    """Settled metered cost, subscription tokens, or unresolved usage.

    `cost_usd` and `overshoot_usd` are never inferred from SDK pricing for
    subscriptions. A valid SDK dollar estimate is retained separately and
    is not a bill. Unknown accounting must be reconciled before dispatch.
    """

    format_version: Literal["1"] = "1"
    accounting: UsageAccounting
    cost_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None
    max_cost_usd: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None
    overshoot_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None
    tokens: Annotated[int, Field(ge=0)] | None
    wall_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    stop: StopKind
    detail: str = ""
    native_cost_estimate_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def _accounting_is_consistent(self) -> Self:
        if self.accounting == "measured":
            if self.cost_usd is None or self.overshoot_usd is None or self.max_cost_usd is None:
                raise ValueError("measured usage requires a cost, cap and overshoot")
        elif self.cost_usd is not None or self.overshoot_usd is not None:
            raise ValueError("subscription and unknown usage cannot claim measured dollar cost")
        if self.accounting == "subscription" and self.tokens is None:
            raise ValueError("subscription usage requires known token totals")
        return self


def usage_record(
    *,
    cost_usd: float | None,
    tokens: int | None,
    max_cost_usd: float | None,
    wall_seconds: float,
    stop: StopKind,
    accounting_trusted: bool,
    detail: str = "",
    billing_mode: BillingMode = "metered",
    native_cost_estimate_usd: float | None = None,
) -> UsageRecord:
    """Publish trusted accounting without converting SDK estimates into a bill.

    Metered usage retains its measured cost and unclamped overshoot.
    Subscription usage requires trusted tokens and keeps an optional native
    dollar estimate separately; unavailable estimates never become zero.
    """

    if billing_mode == "subscription":
        estimate = native_cost_estimate_usd
        if estimate is None:
            estimate = cost_usd
        if estimate is not None and (not math.isfinite(estimate) or estimate < 0):
            estimate = None
        return UsageRecord(
            accounting="subscription" if accounting_trusted and tokens is not None else "unknown",
            cost_usd=None,
            max_cost_usd=max_cost_usd,
            overshoot_usd=None,
            tokens=tokens,
            wall_seconds=wall_seconds,
            stop=stop,
            detail=detail,
            native_cost_estimate_usd=estimate,
        )
    if max_cost_usd is None:
        raise ValueError("metered usage requires a positive cost limit")

    if not accounting_trusted or cost_usd is None or not math.isfinite(cost_usd) or cost_usd < 0:
        return UsageRecord(
            accounting="unknown",
            cost_usd=None,
            max_cost_usd=max_cost_usd,
            overshoot_usd=None,
            tokens=tokens,
            wall_seconds=wall_seconds,
            stop=stop,
            detail=detail,
        )
    return UsageRecord(
        accounting="measured",
        cost_usd=cost_usd,
        max_cost_usd=max_cost_usd,
        overshoot_usd=max(0.0, cost_usd - max_cost_usd),
        tokens=tokens,
        wall_seconds=wall_seconds,
        stop=stop,
        detail=detail,
    )


def _payload(model: BaseModel) -> bytes:
    return model.model_dump_json(indent=2).encode("utf-8") + b"\n"


def write_workspace(run_directory: Path, record: WorkspaceRecord) -> None:
    """Durably replace `workspace.json` in `run_directory` with `record`.

    The bytes are synced to a fresh temporary file, which then replaces the
    record in one rename, and the directory is synced. Every failure
    propagates.
    """

    target = run_directory / WORKSPACE_FILE
    temporary = run_directory / f".{WORKSPACE_FILE}.{secrets.token_hex(8)}.tmp"
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(_payload(record))
            handle.flush()
            durable_fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    fsync_directory(run_directory)


def read_workspace(run_directory: Path) -> WorkspaceRecord | None:
    """The workspace record in `run_directory`, or `None` when the run never wrote one."""

    try:
        text = (run_directory / WORKSPACE_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    return WorkspaceRecord.model_validate_json(text)


def publish_usage(run_directory: Path, record: UsageRecord) -> Path:
    """Publish `usage.json` in `run_directory` exclusively; never replace an existing one."""

    target = run_directory / USAGE_FILE
    atomic_publish_exclusive(target, _payload(record))
    return target


def _recovery_record(record: WorkspaceRecord, *, removed: bool) -> WorkspaceRecord:
    return WorkspaceRecord.model_validate(
        {
            **record.model_dump(exclude={"updated_at"}),
            "phase": "removed" if removed else "unresolved",
            "detail": "removed during recovery" if removed else "removal could not be confirmed",
        }
    )


def recover_workspace(run_directory: Path) -> WorkspaceRecord | None:
    """Reconcile the container an interrupted run in `run_directory` may have left behind.

    A `running` or `unresolved` record with a container ID is force-removed
    and, once Docker confirms it is gone, rewritten as `removed`; otherwise
    it is rewritten as `unresolved`. A `starting` record with a generated
    container name can be reconciled even when creation did not return an ID;
    older records without either identity remain unchanged. Recovery keeps all
    optional receipt fields, fetches no events and never marks a staged export
    published. Return the record now on disk, or `None` when there is none.
    """

    record = read_workspace(run_directory)
    if record is None or record.phase == "removed":
        return record
    container_id = record.container_id
    if container_id is None:
        if record.container_name is None:
            return record
        discovered, known = _docker.find_container(record.container_name)
        if not known or discovered is None:
            updated = _recovery_record(record, removed=known)
            write_workspace(run_directory, updated)
            return updated
        record = WorkspaceRecord.model_validate({**record.model_dump(), "container_id": discovered})
        container_id = discovered
    updated = _recovery_record(record, removed=_docker.remove(container_id))
    write_workspace(run_directory, updated)
    return updated


def update_workspace_event_log(run_directory: Path, event_log: EventLogRecord) -> WorkspaceRecord:
    """Replace only the event export's record in `run_directory`'s `workspace.json`.

    The phase, container identity, and detail are kept as they are on disk.
    Raise `FileNotFoundError` when the run never wrote a record.
    """

    record = read_workspace(run_directory)
    if record is None:
        raise FileNotFoundError(run_directory / WORKSPACE_FILE)
    updated = WorkspaceRecord.model_validate(
        {**record.model_dump(exclude={"updated_at", "event_log"}), "event_log": event_log}
    )
    write_workspace(run_directory, updated)
    return updated
