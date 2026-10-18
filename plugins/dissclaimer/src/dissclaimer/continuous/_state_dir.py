"""The layout of a campaign's state directory, and its small durable-file helpers.

```text
<state-dir>/                         mode 0700, resolved path
  service.json                       ServiceConfig (atomic replace)
  agent-config.json                  the configuration snapshot (published once, exclusive)
  journal.jsonl                      append-only event log; the source of truth
  lock                               flock held by the running `start`
  stop/<nonce>.json                  one StopRequest per `stop` call
  runs/<run_id>/                     mode 0700, owned by this run alone
  cumulative/<finding_key>/<run_id>.json
```

Every name in a path is a fixed name, a run ID, or a hex digest.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from aratest.claims import CheckRecord
from aratest.persistence import durable_fsync, fsync_directory
from aratest.records import load_record, save_record

DEFAULT_ROOT: Final[Path] = Path(".aratest") / "continuous"
"""Where state directories go by default, under the current directory."""


class RecordConflict(Exception):
    """A record file already exists and holds another record than the one recomputed."""


@dataclass(frozen=True, slots=True)
class StateDir:
    """The paths of one campaign's state directory."""

    root: Path

    @classmethod
    def locate(cls, state_dir: Path | None, ara: Path | None) -> StateDir | None:
        """`--state-dir` resolved, or the default directory for `ara`, or `None` for neither."""

        if state_dir is not None:
            return cls(state_dir.resolve())
        if ara is not None:
            return cls((DEFAULT_ROOT / ara.resolve().name).resolve())
        return None

    @property
    def service(self) -> Path:
        return self.root / "service.json"

    @property
    def agent_config(self) -> Path:
        return self.root / "agent-config.json"

    @property
    def journal(self) -> Path:
        return self.root / "journal.jsonl"

    @property
    def lock(self) -> Path:
        return self.root / "lock"

    @property
    def stop(self) -> Path:
        return self.root / "stop"

    @property
    def runs(self) -> Path:
        return self.root / "runs"

    def run(self, run_id: str) -> Path:
        """The directory of run `run_id`."""

        return self.runs / run_id

    def exists(self) -> bool:
        """Whether a campaign was ever created here."""

        return self.service.is_file()

    def running(self) -> bool:
        """Whether a `start` holds this directory's lock now."""

        try:
            descriptor = os.open(self.lock, os.O_RDWR)
        except FileNotFoundError:
            return False
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(descriptor)
        return False


@contextlib.contextmanager
def held_lock(path: Path) -> Iterator[bool]:
    """Hold `flock(LOCK_EX | LOCK_NB)` on `path` for the block; yield whether it was taken."""

    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(descriptor)


def make_private_directory(path: Path) -> None:
    """Create `path` and its missing parents with mode 0700, syncing each new entry's parent."""

    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
        fsync_directory(directory.parent)


def replace_file(path: Path, payload: bytes) -> None:
    """Durably replace `path` with `payload` in one rename, then sync the directory."""

    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            durable_fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    fsync_directory(path.parent)


def write_record_once(record: CheckRecord, path: Path) -> None:
    """Save `record` at `path` unless an equal record is already there (design A11).

    A different record at `path` raises `RecordConflict`; a record is never
    replaced. A new record's directory is created and synced.
    """

    if path.exists():
        if load_record(path) != record:
            raise RecordConflict(f"{path} already holds a different record")
        return
    make_private_directory(path.parent)
    save_record(record, path)
    fsync_directory(path.parent)
