"""The worker process of one run: `python -m dissclaimer.continuous._worker RUN_DIR READY_FD`.

The worker owns its run directory for its whole life through `worker.lock`.
It builds the agent from the campaign's configuration snapshot (nothing
billable), says `ready` on the readiness pipe, and runs the agent only after
the parent writes `go` on its stdin, which the parent does only once
`RunStarted` is durable. End of input before `go` exits without running.

The agent runs on a managed thread. The main thread polls once a second:
SIGTERM and SIGINT only set a flag, and a changed parent PID means the
service died; either asks a `CancellableAgent` to cancel. When `run` returns
or raises, the worker publishes `outcome.json` exclusively. It never reads
the report: the parent does.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import sys
import threading
from pathlib import Path
from types import FrameType
from typing import Final

from aratest.experiments import AgentRegistry, ExperimentAgent, ExperimentRequest
from aratest.persistence import atomic_publish_exclusive
from dissclaimer.agents import CancellableAgent
from dissclaimer.continuous._agents import build
from dissclaimer.continuous._models import WorkerOutcome, WorkerSpec

WORKER_FILE: Final[str] = "worker.json"
REQUEST_FILE: Final[str] = "request.json"
LOCK_FILE: Final[str] = "worker.lock"
LOG_FILE: Final[str] = "worker.log"
OUTCOME_FILE: Final[str] = "outcome.json"
READY: Final[bytes] = b"ready\n"
GO: Final[bytes] = b"go\n"
_POLL_SECONDS: Final[float] = 1.0
_DETAIL_LIMIT: Final[int] = 2000


def _sanitized(error: BaseException) -> str:
    """The exception's message, printable and bounded; never the configuration."""

    text = "".join(char if char.isprintable() else " " for char in str(error))
    return text[:_DETAIL_LIMIT]


class _Signals:
    """A flag the SIGTERM and SIGINT handlers set; nothing else happens in a handler."""

    def __init__(self) -> None:
        self.received = threading.Event()

    def handle(self, signum: int, frame: FrameType | None) -> None:
        self.received.set()


class _Run:
    """The agent's `run`, on its own thread, with what it returned or raised."""

    def __init__(self, agent: ExperimentAgent, request: ExperimentRequest) -> None:
        self.returned: Path | None = None
        self.error: BaseException | None = None
        self._agent = agent
        self._request = request
        self.thread = threading.Thread(target=self._target, name="agent-run", daemon=True)

    def _target(self) -> None:
        try:
            self.returned = self._agent.run(self._request)
        except BaseException as error:
            self.error = error


def _wait_for_go() -> bool:
    """Whether the parent released the run; end of input means it did not."""

    return sys.stdin.buffer.readline() == GO


def work(run_directory: Path, ready_fd: int) -> int:
    """Run the worker of `run_directory`, reporting readiness on `ready_fd`; the exit code."""

    signals = _Signals()
    signal.signal(signal.SIGTERM, signals.handle)
    signal.signal(signal.SIGINT, signals.handle)
    parent = os.getppid()
    lock = os.open(run_directory / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    spec = WorkerSpec.model_validate_json((run_directory / WORKER_FILE).read_text("utf-8"))
    request = ExperimentRequest.model_validate_json(spec.request_path.read_text("utf-8"))
    config = json.loads(spec.config_path.read_text("utf-8"))
    registry = AgentRegistry.default()
    ref = registry.ref(spec.agent.name)
    if (ref.value, ref.distribution) != (spec.agent.entry_point, spec.agent.distribution):
        print(
            f"agent {spec.agent.name!r} is now {ref.value} from {ref.distribution}, "
            "not the campaign's entry point",
            file=sys.stderr,
        )
        return 2
    agent = build(registry.factory(spec.agent.name), config)
    os.write(ready_fd, READY)
    os.close(ready_fd)
    if not _wait_for_go():
        return 0

    run = _Run(agent, request)
    run.thread.start()
    cancelled = False
    while run.thread.is_alive():
        run.thread.join(_POLL_SECONDS)
        if not cancelled and (signals.received.is_set() or os.getppid() != parent):
            cancelled = True
            if isinstance(agent, CancellableAgent):
                agent.request_cancel()
    outcome = WorkerOutcome(
        run_id=spec.run_id,
        returned_path=run.returned,
        error_type=None if run.error is None else type(run.error).__name__,
        error_detail="" if run.error is None else _sanitized(run.error),
        cancel_requested=cancelled,
    )
    atomic_publish_exclusive(
        run_directory / OUTCOME_FILE, outcome.model_dump_json(indent=2).encode("utf-8")
    )
    return 0


def main(arguments: list[str]) -> int:
    """`RUN_DIR READY_FD`: run one worker."""

    run_directory, ready_fd = Path(arguments[0]), int(arguments[1])
    return work(run_directory, ready_fd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
