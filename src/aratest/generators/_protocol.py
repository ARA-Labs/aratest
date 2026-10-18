"""The claim-level `Generator[C]` protocol: a producer of one case batch per call."""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel

from aratest.claims import CaseBatch


class Generator[C: BaseModel](Protocol):
    """A producer of typed case batches for claims bound to case model `C`.

    An implementation sets `case_model` as a plain class or instance
    attribute, never as a frozen-dataclass field or a property.

    `generate()` returns a validated `CaseBatch[C]`. It takes no arguments:
    the generator receives every runtime dependency (an artifact, an agent,
    a budget) when it is constructed.

    A generation failure is raised as an exception, never returned as an
    empty batch. An empty batch means the producer meant to supply no cases,
    and its coverage says so.
    """

    # A plain annotation makes the member read-write, which keeps `C`
    # invariant: a generator of one case model never type-checks as a
    # generator of a wider one. A `@property` would make `C` covariant.
    case_model: type[C]

    def generate(self) -> CaseBatch[C]:
        """Produce one batch of cases of `case_model`."""
        ...
