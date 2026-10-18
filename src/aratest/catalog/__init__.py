"""The relation catalog: the relations `aratest` installs under `aratest.relations`.

Catalog code imports only `aratest.claims` and its own helpers; the
nested `ruff.toml` enforces this. `aratest.catalog.reported` holds the
reported relations, `aratest.catalog.generative` the generative
relations, and `aratest.catalog.cases` the generative case models.
`aratest.catalog.families` holds the experiment families installed under
`aratest.families`; it alone may import `aratest.experiments`, and no
relation imports it.

This package re-exports the relation instances and the case models on
first access (PEP 562); the reported-evidence generator is
`aratest.generators.ReportedEvidence`. It imports nothing itself, so
routing one relation imports only that relation's modules, and the lazy map
holds module names as strings so no relation's source digest grows to cover
the whole catalog.
"""

from collections.abc import Mapping
from importlib import import_module
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from aratest.catalog.agreement import (
        REFERENCE_AGREEMENT,
        AbsoluteComparison,
        AgreementCase,
        AgreementDomain,
        AgreementInput,
        ComputationIdentity,
        DomainCoverage,
        ExactComparison,
        RegisteredInput,
        SourceIdentity,
        TensorDtype,
        TensorLayout,
        TensorSnapshot,
        agreement_digest,
    )
    from aratest.catalog.cases import NullBatch, RunBatch, RunPair
    from aratest.catalog.generative import (
        DIFFERENTIAL,
        EQUIVALENCE,
        INVARIANT,
        MONOTONIC,
        THRESHOLD,
    )
    from aratest.catalog.reported import (
        BEST_BASELINE_CONSISTENCY,
        COMPARATIVE,
        COMPOUND_CONSISTENCY,
        CONSISTENCY,
        NUMERIC_CONSTRAINT,
        REPORTED_COUNT,
        CellPair,
        NumericCase,
        ReportedCountCase,
    )

__all__ = [
    "BEST_BASELINE_CONSISTENCY",
    "COMPARATIVE",
    "COMPOUND_CONSISTENCY",
    "CONSISTENCY",
    "DIFFERENTIAL",
    "EQUIVALENCE",
    "INVARIANT",
    "MONOTONIC",
    "NUMERIC_CONSTRAINT",
    "REFERENCE_AGREEMENT",
    "REPORTED_COUNT",
    "THRESHOLD",
    "AbsoluteComparison",
    "AgreementCase",
    "AgreementDomain",
    "AgreementInput",
    "CellPair",
    "ComputationIdentity",
    "DomainCoverage",
    "ExactComparison",
    "NullBatch",
    "NumericCase",
    "RegisteredInput",
    "ReportedCountCase",
    "RunBatch",
    "RunPair",
    "SourceIdentity",
    "TensorDtype",
    "TensorLayout",
    "TensorSnapshot",
    "agreement_digest",
]

_AGREEMENT: Final[str] = "aratest.catalog.agreement"
_CASES: Final[str] = "aratest.catalog.cases"
_GENERATIVE: Final[str] = "aratest.catalog.generative"
_REPORTED: Final[str] = "aratest.catalog.reported"

_LAZY_EXPORTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "REFERENCE_AGREEMENT": _AGREEMENT,
        "AbsoluteComparison": _AGREEMENT,
        "AgreementCase": _AGREEMENT,
        "AgreementDomain": _AGREEMENT,
        "AgreementInput": _AGREEMENT,
        "ComputationIdentity": _AGREEMENT,
        "DomainCoverage": _AGREEMENT,
        "ExactComparison": _AGREEMENT,
        "RegisteredInput": _AGREEMENT,
        "SourceIdentity": _AGREEMENT,
        "TensorDtype": _AGREEMENT,
        "TensorLayout": _AGREEMENT,
        "TensorSnapshot": _AGREEMENT,
        "agreement_digest": _AGREEMENT,
        "BEST_BASELINE_CONSISTENCY": _REPORTED,
        "COMPARATIVE": _REPORTED,
        "COMPOUND_CONSISTENCY": _REPORTED,
        "CONSISTENCY": _REPORTED,
        "CellPair": _REPORTED,
        "NUMERIC_CONSTRAINT": _REPORTED,
        "NumericCase": _REPORTED,
        "REPORTED_COUNT": _REPORTED,
        "ReportedCountCase": _REPORTED,
        "DIFFERENTIAL": _GENERATIVE,
        "EQUIVALENCE": _GENERATIVE,
        "INVARIANT": _GENERATIVE,
        "MONOTONIC": _GENERATIVE,
        "THRESHOLD": _GENERATIVE,
        "NullBatch": _CASES,
        "RunBatch": _CASES,
        "RunPair": _CASES,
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
