"""Property testing for Agent-Native Research Artifacts.

The top level holds the names a first-time caller uses: the three operations
(`bind`, `check`, `replay`), the declaration and artifact models, case
batches, generators, the relation registry, the claim outcomes, and the
check record. Extension contracts, exceptions, and the catalog live in their
submodules: `aratest.claims`, `aratest.generators`, `aratest.records`,
`aratest.experiments`, `aratest.catalog`, and `aratest.ara`.

Every name is imported on first access (PEP 562), so importing an `aratest`
submodule does not load anything else. The lazy map holds module names as
strings: a static import would join every relation's source digest closure.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from aratest._version import __version__
    from aratest.claims import (
        Artifact,
        BoundClaim,
        Case,
        CaseBatch,
        CheckRecord,
        ClaimResult,
        ClaimText,
        Coverage,
        Declaration,
        Holds,
        Inconclusive,
        InMemoryArtifact,
        Measurement,
        MeasurementSet,
        NoVerdict,
        ObservedCount,
        Provenance,
        RelationRegistry,
        SchemaRef,
        StatusPolicy,
        Violated,
        bind,
        check,
    )
    from aratest.generators import Generator, frequency, one_of
    from aratest.records import ReplayReport, replay

__all__ = [
    "Artifact",
    "BoundClaim",
    "Case",
    "CaseBatch",
    "CheckRecord",
    "ClaimResult",
    "ClaimText",
    "Coverage",
    "Declaration",
    "Generator",
    "Holds",
    "InMemoryArtifact",
    "Inconclusive",
    "Measurement",
    "MeasurementSet",
    "NoVerdict",
    "ObservedCount",
    "Provenance",
    "RelationRegistry",
    "ReplayReport",
    "SchemaRef",
    "StatusPolicy",
    "Violated",
    "__version__",
    "bind",
    "check",
    "frequency",
    "one_of",
    "replay",
]

_CLAIMS: Final[str] = "aratest.claims"
_GENERATORS: Final[str] = "aratest.generators"
_RECORDS: Final[str] = "aratest.records"

_LAZY_EXPORTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "__version__": "aratest._version",
        # Operations.
        "bind": _CLAIMS,
        "check": _CLAIMS,
        "replay": _RECORDS,
        # Declarations and artifacts.
        "Declaration": _CLAIMS,
        "Provenance": _CLAIMS,
        "Artifact": _CLAIMS,
        "ClaimText": _CLAIMS,
        "InMemoryArtifact": _CLAIMS,
        "Measurement": _CLAIMS,
        "MeasurementSet": _CLAIMS,
        "ObservedCount": _CLAIMS,
        # Cases.
        "Case": _CLAIMS,
        "CaseBatch": _CLAIMS,
        "Coverage": _CLAIMS,
        "SchemaRef": _CLAIMS,
        # Generators.
        "Generator": _GENERATORS,
        "one_of": _GENERATORS,
        "frequency": _GENERATORS,
        # Binding and the relation registry.
        "BoundClaim": _CLAIMS,
        "RelationRegistry": _CLAIMS,
        # Results.
        "ClaimResult": _CLAIMS,
        "Holds": _CLAIMS,
        "Violated": _CLAIMS,
        "Inconclusive": _CLAIMS,
        "NoVerdict": _CLAIMS,
        "StatusPolicy": _CLAIMS,
        # Records.
        "CheckRecord": _CLAIMS,
        "ReplayReport": _RECORDS,
    }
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
