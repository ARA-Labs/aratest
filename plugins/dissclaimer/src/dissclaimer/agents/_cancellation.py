"""The optional cancellation contract a worker may use on an experiment agent."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class CancellableAgent(Protocol):
    """An experiment agent whose running `run` can be asked to stop early.

    `request_cancel` only sets a flag: it is idempotent, never blocks, and
    is safe to call from another thread or from a signal handler. The
    running `run` observes the flag, stops its remote work, and still
    publishes a terminal report when it safely can.
    """

    def request_cancel(self) -> None:
        """Ask the running `run`, if any, to stop as soon as it safely can."""
        ...
