"""The host's bounded export of the OpenHands conversation events, and its persisted record.

The session serializes the events it observed through the SDK, one JSON
object per event. `prepare_event_log` screens every serialized event for the
provider key, in the raw bytes and in every decoded JSON string and object
key, and keeps the largest leading run of events that fits the byte budget.
`write_event_log` then stages the kept bytes as a new private file. The two
steps are separate so that a collector abandoned at its deadline can never
write anything: only the session thread writes.

The export is a diagnostic, not an audit log: the events come from a
container that model-written code controls, and the SDK cache they are read
from may be incomplete. `EventLogRecord` keeps missing, withheld, truncated,
and unpublished exports distinguishable. Nothing here imports OpenHands.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, Field, model_validator

from aratest.persistence import durable_fsync, fsync_directory

EVENT_LOG_NAME: Final[str] = "openhands-events.jsonl"
"""The host-written event file in a run's support directory; the model's archive may not use it."""

EventLogRefresh = Literal["returned", "failed", "timed_out", "not_attempted"]
"""What happened to the SDK's reconciliation call. `returned` does not mean every page arrived."""

EventLogSource = Literal["cached", "after_refresh"]
"""Which snapshot of the SDK's event cache was exported: before or after reconciliation."""

EventLogStatus = Literal["staged", "published", "withheld", "unavailable", "publish_failed"]
"""Where the export stands: prepared before teardown, linked into the support directory,
held back because it contains the key, never safely prepared, or prepared but not linked."""

PreparationOutcome = Literal["usable", "withheld", "unavailable"]
"""Whether a prepared snapshot can be written, holds the key, or could not be examined."""

INVALID_JSON: Final[str] = "invalid_json"
SERIALIZATION_FAILED: Final[str] = "serialization_failed"

_SHA256_HEX: Final[frozenset[str]] = frozenset("0123456789abcdef")
_ARTIFACT_STATUSES: Final[frozenset[str]] = frozenset({"staged", "published", "publish_failed"})
_FILE_MODE: Final[int] = 0o600

type Count = Annotated[int, Field(ge=0)]


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and set(value) <= _SHA256_HEX


class EventLogRecord(BaseModel, frozen=True, extra="forbid"):
    """The host's account of one run's event export, kept in `workspace.json`.

    `events_seen` counts the events in the exported snapshot and
    `events_written` those that fit the byte budget; fewer written than seen
    means the file was cut short at an event boundary. `bytes` and `sha256`
    describe the prepared file, including an empty one. A `withheld` or
    `unavailable` export has no file: nothing written, no digest, and an
    `unavailable` one has no snapshot and so no source and no count.
    `detail` holds only fixed host reason codes and exception type names.
    """

    refresh: EventLogRefresh
    source: EventLogSource | None
    status: EventLogStatus
    events_seen: Count
    events_written: Count
    bytes: Count
    sha256: str | None
    detail: str = ""

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.events_written > self.events_seen:
            raise ValueError("events_written cannot exceed events_seen")
        if self.status in _ARTIFACT_STATUSES:
            if self.source is None:
                raise ValueError(f"a {self.status} export names its source snapshot")
            if self.sha256 is None or not _is_sha256(self.sha256):
                raise ValueError(f"a {self.status} export has a lowercase SHA-256 digest")
            return self
        if self.events_written or self.bytes or self.sha256 is not None:
            raise ValueError(f"a {self.status} export has no file, so nothing written")
        if self.status == "withheld" and self.source is None:
            raise ValueError("a withheld export names the snapshot that was screened")
        if self.status == "unavailable" and (self.source is not None or self.events_seen):
            raise ValueError("an unavailable export has no snapshot, so no source or count")
        return self


class PreparedEventLog(BaseModel, frozen=True, extra="forbid"):
    """One fully examined snapshot, ready for the session thread to write.

    `payload` is the kept JSONL, at most the byte budget; it is excluded from
    every serialization so event content can never reach `workspace.json`.
    """

    outcome: PreparationOutcome
    events_seen: Count
    events_written: Count
    payload: bytes = Field(default=b"", repr=False, exclude=True)
    sha256: str | None
    detail: str = ""


def _strings(value: object) -> Iterator[str]:
    """Every string value and object key in decoded JSON, without recursion."""

    stack: list[object] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            yield current
        elif isinstance(current, dict):
            for key, item in current.items():
                yield key
                stack.append(item)
        elif isinstance(current, list):
            stack.extend(current)


def _holds_secret(raw: bytes, decoded: object, secrets: tuple[str, ...]) -> bool:
    if any(secret.encode("utf-8") in raw for secret in secrets):
        return True
    return any(secret in text for text in _strings(decoded) for secret in secrets)


def _unavailable(detail: str) -> PreparedEventLog:
    return PreparedEventLog(
        outcome="unavailable", events_seen=0, events_written=0, sha256=None, detail=detail
    )


def prepare_event_log(
    serialized: Iterable[bytes], *, max_bytes: int, forbidden: tuple[str, ...]
) -> PreparedEventLog:
    """Screen each serialized event in `serialized` and keep the largest prefix that fits.

    Each item is one event's JSON object as UTF-8 bytes; the kept file holds
    each kept event followed by one LF, at most `max_bytes` in all. Once an
    event does not fit, no later event is kept, but every event is still
    screened. Any nonempty `forbidden` string found in an event's bytes or in
    a decoded string or key withholds the whole snapshot. An item that is not
    a JSON object, or an exception while producing the items, makes the
    snapshot unavailable; no partial preparation is ever returned as usable.
    """

    secrets = tuple(secret for secret in forbidden if secret)
    chunks: list[bytes] = []
    digest = hashlib.sha256()
    kept_bytes = 0
    seen = 0
    fits = True
    withheld = False
    iterator = iter(serialized)
    while True:
        try:
            raw = next(iterator)
        except StopIteration:
            break
        except Exception as error:
            return _unavailable(f"{SERIALIZATION_FAILED} ({type(error).__name__})")
        seen += 1
        if withheld:
            continue
        try:
            decoded = json.loads(raw)
        except (ValueError, RecursionError):
            return _unavailable(INVALID_JSON)
        if not isinstance(decoded, dict):
            return _unavailable(INVALID_JSON)
        if _holds_secret(raw, decoded, secrets):
            withheld = True
            chunks.clear()
            continue
        line = raw + b"\n"
        if fits and kept_bytes + len(line) <= max_bytes:
            chunks.append(line)
            digest.update(line)
            kept_bytes += len(line)
        else:
            fits = False
    if withheld:
        return PreparedEventLog(outcome="withheld", events_seen=seen, events_written=0, sha256=None)
    return PreparedEventLog(
        outcome="usable",
        events_seen=seen,
        events_written=len(chunks),
        payload=b"".join(chunks),
        sha256=digest.hexdigest(),
    )


def unavailable_record(refresh: EventLogRefresh, detail: str) -> EventLogRecord:
    """The record of an export for which no snapshot could be safely prepared."""

    return EventLogRecord(
        refresh=refresh,
        source=None,
        status="unavailable",
        events_seen=0,
        events_written=0,
        bytes=0,
        sha256=None,
        detail=detail,
    )


def write_event_log(
    prepared: PreparedEventLog,
    target: Path,
    *,
    refresh: EventLogRefresh,
    source: EventLogSource,
    detail: str = "",
) -> EventLogRecord:
    """Stage `prepared` at the new file `target` and return its record.

    A usable payload is written to a file created exclusively, without
    following a link, with mode 0600, and synced with its directory; the
    record is then `staged`. A file this call created is removed if writing
    it fails, and the error propagates; an existing `target` is never
    touched. A withheld or unavailable preparation creates no file. `detail`
    is joined to the preparation's own reason code.
    """

    reasons = "; ".join(reason for reason in (prepared.detail, detail) if reason)
    if prepared.outcome == "unavailable":
        return unavailable_record(refresh, reasons)
    if prepared.outcome == "withheld":
        return EventLogRecord(
            refresh=refresh,
            source=source,
            status="withheld",
            events_seen=prepared.events_seen,
            events_written=0,
            bytes=0,
            sha256=None,
            detail=reasons,
        )
    descriptor = os.open(
        target,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        _FILE_MODE,
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(prepared.payload)
            handle.flush()
            durable_fsync(handle.fileno())
        fsync_directory(target.parent)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return EventLogRecord(
        refresh=refresh,
        source=source,
        status="staged",
        events_seen=prepared.events_seen,
        events_written=prepared.events_written,
        bytes=len(prepared.payload),
        sha256=prepared.sha256,
        detail=reasons,
    )
