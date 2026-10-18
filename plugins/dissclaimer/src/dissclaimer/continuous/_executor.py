"""Starting worker processes, the start handshake, signals, and liveness.

There is one executor: each run's worker is a child process in its own
session (its PID is its process-group ID), with output redirected to
`worker.log`. The handshake uses two pipes and never the log: the worker
writes `ready` on a pipe the parent passes it, and the parent writes `go`
on the worker's stdin only after `RunStarted` is durable. A worker holds
`worker.lock` for its whole life, so whether it still runs is known from
the lock, never from a PID that may have been reused.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import select
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Final

from dissclaimer.continuous._worker import GO, LOCK_FILE, LOG_FILE, READY

READY_TIMEOUT_SECONDS: Final[float] = 120.0
"""How long a new worker may take to build its agent and say `ready`."""


@dataclass(slots=True)
class Worker:
    """A worker this session started: its process, stdin, and the times that bound it."""

    run_id: str
    run_directory: Path
    process: subprocess.Popen[bytes]
    stdin: IO[bytes] | None
    started: float = field(default_factory=time.monotonic)
    kill_at: float | None = None

    @property
    def pid(self) -> int:
        """The worker's PID, which is also its process-group ID."""

        return self.process.pid


def _read_ready(descriptor: int, deadline: float) -> bool:
    received = b""
    while not received.endswith(b"\n"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        readable, _, _ = select.select([descriptor], [], [], remaining)
        if not readable:
            return False
        chunk = os.read(descriptor, 64)
        if not chunk:
            return False
        received += chunk
    return received == READY


def launch(run_id: str, run_directory: Path) -> Worker | None:
    """Start the worker of `run_directory` and wait for it to say `ready`.

    Return the waiting worker, or `None` when it exited or stayed silent
    before saying `ready`; such a worker has been told to exit (its stdin is
    closed) and reaped, and never ran the agent.
    """

    ready_read, ready_write = os.pipe()
    log_fd = os.open(run_directory / LOG_FILE, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(log_fd, "ab") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "dissclaimer.continuous._worker",
                str(run_directory),
                str(ready_write),
            ],
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
            pass_fds=(ready_write,),
        )
    os.close(ready_write)
    try:
        ready = _read_ready(ready_read, time.monotonic() + READY_TIMEOUT_SECONDS)
    finally:
        os.close(ready_read)
    worker = Worker(run_id, run_directory, process, process.stdin)
    if ready:
        return worker
    abort(worker)
    try:
        process.wait(timeout=READY_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        signal_group(process.pid, signal.SIGKILL)
        process.wait()
    return None


def release(worker: Worker) -> None:
    """Tell a ready worker to run its agent."""

    stdin = worker.stdin
    if stdin is None:
        return
    with contextlib.suppress(BrokenPipeError):
        stdin.write(GO)
        stdin.flush()
    with contextlib.suppress(BrokenPipeError):
        stdin.close()
    worker.stdin = None


def abort(worker: Worker) -> None:
    """Tell a ready worker to exit without running its agent (end of input before `go`)."""

    stdin = worker.stdin
    if stdin is not None:
        with contextlib.suppress(BrokenPipeError):
            stdin.close()
    worker.stdin = None


def signal_group(pid: int, signum: signal.Signals) -> None:
    """Send `signum` to the process group led by worker `pid`, if it still exists."""

    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signum)


def lock_free(run_directory: Path) -> bool:
    """Whether no worker holds the run's `worker.lock` (it exited, or never started)."""

    try:
        descriptor = os.open(run_directory / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except FileNotFoundError:
        return True
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(descriptor)
    return True


def exited(worker: Worker) -> bool:
    """Whether the worker process ended and released its lock."""

    return worker.process.poll() is not None and lock_free(worker.run_directory)
