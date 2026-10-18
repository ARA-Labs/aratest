"""The host's bounded, screened export of the OpenHands conversation events.

Each test feeds inline serialized events to the production preparation and
writer, in its own `TemporaryDirectory` where files are involved, and checks
what was kept, what was written, and what the persisted record says.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

import pytest
from dissclaimer.agents.openhands import EventLogRecord, WorkspaceRecord, read_workspace
from dissclaimer.agents.openhands._events import (
    PreparedEventLog,
    prepare_event_log,
    write_event_log,
)
from dissclaimer.agents.openhands._state import update_workspace_event_log, write_workspace
from hypothesis import example, given
from hypothesis import strategies as st
from pydantic import ValidationError

_SECRET: Final = 'sk-"quoted\\slash\ttab-ключ'
_CONTAINER: Final = "a" * 64
_IMAGE: Final = "ghcr.io/openhands/agent-server@sha256:" + "b" * 64

_json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=8),
    lambda children: (
        st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=6), children, max_size=3)
    ),
    max_leaves=8,
)
_events = st.lists(st.dictionaries(st.text(max_size=6), _json_values, max_size=4), max_size=8)


def _serialized(*events: object) -> list[bytes]:
    return [json.dumps(event).encode("utf-8") for event in events]


def _prepare(events: list[bytes], max_bytes: int) -> PreparedEventLog:
    return prepare_event_log(events, max_bytes=max_bytes, forbidden=(_SECRET,))


def _stage(prepared: PreparedEventLog, target: Path) -> EventLogRecord:
    return write_event_log(prepared, target, refresh="returned", source="after_refresh")


@given(events=_events, max_bytes=st.integers(min_value=1, max_value=400))
# Each event below serializes to its pad length plus 12 bytes with its newline.
# Both events fit exactly, then the budget is one byte short of the second.
@example(events=[{"pad": "x" * 10}, {"pad": "x" * 20}], max_bytes=54)
@example(events=[{"pad": "x" * 10}, {"pad": "x" * 20}], max_bytes=53)
# The first event alone is over the budget.
@example(events=[{"pad": "x" * 50}, {"pad": "x" * 5}], max_bytes=39)
# The third event would fit after the second, but truncation stops at the second.
@example(events=[{"pad": "x" * 10}, {"pad": "x" * 30}, {"pad": "x" * 5}], max_bytes=61)
@example(events=[], max_bytes=1)
def test_the_written_file_is_the_largest_fitting_prefix_of_whole_events(
    events: list[dict[str, object]], max_bytes: int
) -> None:
    serialized = _serialized(*events)
    lines = [event + b"\n" for event in serialized]
    kept = 0
    while kept < len(lines) and sum(map(len, lines[: kept + 1])) <= max_bytes:
        kept += 1
    expected = b"".join(lines[:kept])

    with TemporaryDirectory() as temporary:
        target = Path(temporary, "events.jsonl")
        record = _stage(_prepare(serialized, max_bytes), target)

        assert target.read_bytes() == expected
        assert (record.status, record.events_seen, record.events_written) == (
            "staged",
            len(events),
            kept,
        )
        assert record.bytes == len(expected)
        assert record.sha256 == hashlib.sha256(expected).hexdigest()
        assert [json.loads(line) for line in expected.splitlines()] == events[:kept]


def _escaped(text: str) -> str:
    return json.dumps(text, ensure_ascii=True)


@pytest.mark.parametrize(
    "secret_event",
    [
        json.dumps({"value": f"key={_SECRET}"}, ensure_ascii=False),
        json.dumps({"value": f"key={_SECRET}"}, ensure_ascii=True),
        json.dumps({_SECRET: 1}, ensure_ascii=True),
        json.dumps({"deep": [{"x": [_SECRET]}]}, ensure_ascii=True),
        '{"value": ' + _escaped(_SECRET).replace("s", "\\u0073", 1) + "}",
    ],
    ids=["raw-value", "escaped-value", "escaped-key", "nested", "unicode-escaped-ascii"],
)
@pytest.mark.parametrize("position", ["retained-prefix", "discarded-suffix"])
def test_a_secret_anywhere_withholds_the_whole_snapshot(secret_event: str, position: str) -> None:
    plain = _serialized({"step": 1}, {"step": 2})
    secret = secret_event.encode("utf-8")
    events = [secret, *plain] if position == "retained-prefix" else [*plain, secret]
    budget = len(plain[0]) + 1 if position == "discarded-suffix" else 10_000
    with TemporaryDirectory() as temporary:
        target = Path(temporary, "events.jsonl")

        prepared = _prepare(events, budget)
        record = _stage(prepared, target)

        assert prepared.payload == b""
        assert not target.exists()
        assert (record.status, record.events_seen, record.events_written) == ("withheld", 3, 0)
        assert (record.bytes, record.sha256) == (0, None)


def _failing() -> Iterator[bytes]:
    yield b'{"step": 1}'
    raise TypeError("serialization failed")


@pytest.mark.parametrize(
    "events",
    [
        [b'{"step": 1}', b"{not json"],
        [b'{"step": 1}', b"[1, 2]"],
        [b'{"step": 1}', b"\xff\xfe"],
        None,
    ],
    ids=["invalid-json", "not-an-object", "invalid-utf8", "serialization-raises"],
)
def test_an_unexaminable_snapshot_is_unavailable_and_writes_nothing(
    events: list[bytes] | None,
) -> None:
    with TemporaryDirectory() as temporary:
        target = Path(temporary, "events.jsonl")

        prepared = prepare_event_log(
            _failing() if events is None else events, max_bytes=10_000, forbidden=(_SECRET,)
        )
        record = _stage(prepared, target)

        assert prepared.payload == b""
        assert not target.exists()
        assert (record.status, record.source, record.events_seen) == ("unavailable", None, 0)
        assert record.detail != ""


@pytest.mark.parametrize("occupant", ["file", "symlink", "dangling-symlink"])
def test_staging_never_replaces_or_follows_an_existing_path(occupant: str) -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        outside = root / "outside.txt"
        outside.write_bytes(b"unchanged\n")
        target = root / "events.jsonl"
        if occupant == "file":
            target.write_bytes(b"occupied\n")
        elif occupant == "symlink":
            target.symlink_to(outside)
        else:
            target.symlink_to(root / "missing.txt")
        before = os.readlink(target) if target.is_symlink() else target.read_bytes()

        with pytest.raises(FileExistsError):
            _stage(_prepare(_serialized({"step": 1}), 10_000), target)

        after = os.readlink(target) if target.is_symlink() else target.read_bytes()
        assert after == before
        assert outside.read_bytes() == b"unchanged\n"
        assert not (root / "missing.txt").exists()


def test_a_staged_file_is_private() -> None:
    with TemporaryDirectory() as temporary:
        target = Path(temporary, "events.jsonl")

        _stage(_prepare(_serialized({"step": 1}), 10_000), target)

        mode = os.lstat(target).st_mode
        assert stat.S_ISREG(mode) and stat.S_IMODE(mode) == 0o600


_DIGEST: Final = hashlib.sha256(b"").hexdigest()


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "staged", "events_seen": 1, "events_written": 2, "sha256": _DIGEST},
        {"status": "staged", "sha256": None},
        {"status": "published", "sha256": "A" * 64},
        {"status": "publish_failed", "source": None, "sha256": _DIGEST},
        {"status": "withheld", "events_written": 1, "events_seen": 1},
        {"status": "withheld", "bytes": 3},
        {"status": "withheld", "sha256": _DIGEST},
        {"status": "withheld", "source": None},
        {"status": "unavailable", "source": "cached"},
        {"status": "unavailable", "source": None, "events_seen": 4},
    ],
    ids=[
        "written-exceeds-seen",
        "staged-without-digest",
        "uppercase-digest",
        "artifact-without-source",
        "withheld-with-events",
        "withheld-with-bytes",
        "withheld-with-digest",
        "withheld-without-source",
        "unavailable-with-source",
        "unavailable-with-count",
    ],
)
def test_an_inconsistent_record_is_refused(fields: dict[str, object]) -> None:
    base: dict[str, object] = {
        "refresh": "returned",
        "source": "cached",
        "events_seen": 0,
        "events_written": 0,
        "bytes": 0,
        "sha256": None,
    }

    with pytest.raises(ValidationError):
        EventLogRecord.model_validate({**base, **fields})


def test_the_event_record_round_trips_through_workspace_state_and_its_update() -> None:
    with TemporaryDirectory() as temporary:
        run_directory = Path(temporary)
        staged = _stage(_prepare(_serialized({"step": 1}, {"step": 2}), 15), run_directory / "e")
        write_workspace(
            run_directory,
            WorkspaceRecord(
                phase="removed", container_id=_CONTAINER, image=_IMAGE, event_log=staged
            ),
        )

        written = read_workspace(run_directory)
        assert written is not None and written.event_log == staged
        published = staged.model_copy(update={"status": "published"})
        update_workspace_event_log(run_directory, published)

        record = read_workspace(run_directory)
        assert record is not None
        assert (record.phase, record.container_id, record.event_log) == (
            "removed",
            _CONTAINER,
            published,
        )
        assert (published.events_seen, published.events_written) == (2, 1)
