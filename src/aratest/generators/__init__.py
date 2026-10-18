"""The claim-level generators: the `Generator[C]` protocol, its combinators, and reported evidence.

A generator produces one validated `CaseBatch[C]` per `generate()` call for
claims bound to case model `C`. `one_of` and `frequency` choose one component
per call by deterministic weighted round-robin and run only that one. Budgets,
retries, and choosing which claim to try next belong to callers.

`ReportedEvidence` is the generator of reported cases: it resolves a
declaration routed to a reported relation against an artifact's measurements.

`case_batches` is a Hypothesis strategy of valid case batches for tests.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from aratest.generators._combinators import frequency, one_of
from aratest.generators._errors import GeneratorCompositionError
from aratest.generators._protocol import Generator
from aratest.generators._reported import NotReportedKind, ReportedEvidence

if TYPE_CHECKING:
    from aratest.generators._strategies import case_batches

__all__ = [
    "Generator",
    "GeneratorCompositionError",
    "NotReportedKind",
    "ReportedEvidence",
    "case_batches",
    "frequency",
    "one_of",
]

# The Hypothesis helper is loaded on first access (PEP 562), so importing this
# package does not import Hypothesis. The map holds module names as strings:
# a static import, even inside `__getattr__`, would join every relation's
# source digest closure.
_LAZY_EXPORTS: Final[Mapping[str, str]] = MappingProxyType(
    {"case_batches": "aratest.generators._strategies"}
)


def __getattr__(name: str) -> object:
    """Import the module that defines a lazily exported `name` on first access."""

    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
