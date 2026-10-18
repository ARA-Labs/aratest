"""The experiment-agent Protocol, the output-path policy, and exclusive report publication.

An agent receives one `ExperimentRequest`, writes its terminal
`ExperimentReport` to `request.output_path`, and returns that path. The
returned path is the completion signal: a file that merely exists is not.

A report is published exclusively: it appears at its path all at once, and
it never replaces anything already there. Every attempt writes into a fresh
directory that only its run owns, so a stale report from an earlier attempt
can never be read as this attempt's result.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Protocol

from aratest.experiments._schemas import ExperimentReport, ExperimentRequest
from aratest.persistence import atomic_publish_exclusive


class ExperimentAgent(Protocol):
    """Something that runs one experiment request and publishes its terminal report.

    Configuration such as the model, provider, runtime, and budget is given
    when the agent is constructed, never through `run`. Planning, building
    an environment, and retrying execution all happen inside `run`.
    """

    def run(self, request: ExperimentRequest) -> Path:
        """Write the terminal report to `request.output_path` atomically, then return that path.

        Publish the report without replacing anything already at the path,
        for example with `write_report_atomically`, before returning. Report
        a failed or declined experiment in the report's status and reason;
        raise only when no report can be written.
        """
        ...


class OutputPathRejected(Exception):
    """A report output path that the publication policy refuses.

    `path` is the refused path and `detail` says why. The path must be
    absolute and normalized, and its parent must be an existing directory,
    not a symlink, that only the current user owns and can write to.
    """

    def __init__(self, path: Path, detail: str) -> None:
        super().__init__(f"{path}: {detail}")
        self.path = path
        self.detail = detail


class OutputPathOccupied(OutputPathRejected):
    """Something already exists at a report output path: a file, a directory, or a symlink.

    A dangling symlink counts. Nothing at the path is modified; a retry
    needs a fresh output directory.
    """


def _is_normalized(path: Path) -> bool:
    return path.is_absolute() and ".." not in path.parts and os.path.normpath(path) == str(path)


def require_fresh_output(path: Path) -> Path:
    """`path` when a report may be published there; raise when the policy refuses it.

    Raise `OutputPathRejected` unless `path` is absolute and normalized and
    its parent is an existing real directory (not a symlink) owned by the
    current user and writable by no group or other user. Raise
    `OutputPathOccupied` when anything at all is at `path`, including a
    dangling symlink. Nothing is created or modified.

    The check guards against mistakes, not against the directory's owner:
    exclusive publication still refuses a file that appears after the check.
    """

    if not _is_normalized(path):
        raise OutputPathRejected(path, "the output path must be absolute and normalized")
    try:
        parent = path.parent.lstat()
    except FileNotFoundError as error:
        raise OutputPathRejected(path, "the output directory does not exist") from error
    except NotADirectoryError as error:
        raise OutputPathRejected(path, "the output directory is not a directory") from error
    if stat.S_ISLNK(parent.st_mode):
        raise OutputPathRejected(path, "the output directory is a symlink")
    if not stat.S_ISDIR(parent.st_mode):
        raise OutputPathRejected(path, "the output directory is not a directory")
    if hasattr(os, "geteuid") and parent.st_uid != os.geteuid():
        raise OutputPathRejected(path, "the output directory is owned by another user")
    if parent.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise OutputPathRejected(
            path, "the output directory is writable by its group or by other users"
        )
    try:
        path.lstat()
    except FileNotFoundError:
        return path
    raise OutputPathOccupied(path, "something already exists at the output path")


def write_report_atomically(report: ExperimentReport, path: Path) -> Path:
    """Publish `report` as UTF-8 JSON at the new file `path`, then return `path`.

    `path` must pass `require_fresh_output`, which raises otherwise. The
    bytes are written and synced to a temporary file in the same directory,
    then linked at `path` without replacing anything: a file that appears
    there in the meantime makes publication fail with `FileExistsError`.
    Every failure propagates and leaves no temporary file behind.

    Atomic visibility is not crash durability: the file and directory are
    synced, which survives a crash only on filesystems that honour those
    syncs.
    """

    require_fresh_output(path)
    payload = report.model_dump_json(indent=2).encode("utf-8") + b"\n"
    atomic_publish_exclusive(path, payload)
    return path
