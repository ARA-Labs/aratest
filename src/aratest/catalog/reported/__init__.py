"""The reported relations: claims decided from numbers the artifact already reports.

Pair-based relations share `CellPair`; finite numeric constraints use
`NumericCase`, and exact count constraints use `ReportedCountCase`.
All resolve their cases through the `aratest.generators.ReportedEvidence`
generator:

- `consistency` (`CONSISTENCY`): a treatment against a baseline at every
  in-scope value, or at least `min_pass` of them;
- `comparative` (`COMPARATIVE`): a subject against a reference in scope, with
  widened values classified against the claim's own text;
- `compound_consistency` (`COMPOUND_CONSISTENCY`): per group, a consistency
  scan plus a one-sided ID check;
- `best_baseline_consistency` (`BEST_BASELINE_CONSISTENCY`): a treatment
  against every baseline the measurements report;
- `numeric_constraint` (`NUMERIC_CONSTRAINT`): finite arithmetic constraints
  over explicitly selected reported measurements;
- `reported_count` (`REPORTED_COUNT`): exact numerator predicates over
  a complete population of distinct source counts with declared denominators.

Every name is loaded on first access (PEP 562), so importing one relation's
module, as entry-point routing does, does not import the others. The map
holds module names as strings: a static import would join every relation's
source digest closure.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from aratest.catalog.reported._cases import CellPair
    from aratest.catalog.reported._count_models import (
        ReportedCountCase,
        ReportedCountComparator,
        ReportedCountDomain,
        ReportedCountMember,
        ReportedCountPredicate,
        ReportedCountProblem,
        ReportedCountResolution,
        ReportedCountSelector,
    )
    from aratest.catalog.reported._domains import (
        BestBaselineConsistencyDomain,
        ComparativeDomain,
        Comparator,
        CompoundConsistencyDomain,
        ConsistencyDomain,
        GroupOverride,
        OrdinaryComparator,
        RatioComparator,
    )
    from aratest.catalog.reported._gate import PairOutcome, id_outcome, pair_outcome
    from aratest.catalog.reported._numeric_models import (
        NumericBound,
        NumericCase,
        NumericComparison,
        NumericDomain,
        NumericInputs,
        NumericInputsCase,
        NumericMember,
        NumericProblem,
        NumericResolution,
        NumericRounded,
        NumericSelector,
        NumericTerm,
    )
    from aratest.catalog.reported._pairing import (
        CaseOutsideDomain,
        OperandProblem,
        OperandProblemReason,
        PairResolution,
        ReportedPairing,
    )
    from aratest.catalog.reported.best_baseline import (
        BEST_BASELINE_CONSISTENCY,
        BestBaselineConsistencyRelation,
    )
    from aratest.catalog.reported.comparative import COMPARATIVE, ComparativeRelation
    from aratest.catalog.reported.compound import (
        COMPOUND_CONSISTENCY,
        CompoundConsistencyRelation,
    )
    from aratest.catalog.reported.consistency import CONSISTENCY, ConsistencyRelation
    from aratest.catalog.reported.count import REPORTED_COUNT, ReportedCountRelation
    from aratest.catalog.reported.numeric import NUMERIC_CONSTRAINT, NumericConstraintRelation

__all__ = [
    "BEST_BASELINE_CONSISTENCY",
    "COMPARATIVE",
    "COMPOUND_CONSISTENCY",
    "CONSISTENCY",
    "NUMERIC_CONSTRAINT",
    "REPORTED_COUNT",
    "BestBaselineConsistencyDomain",
    "BestBaselineConsistencyRelation",
    "CaseOutsideDomain",
    "CellPair",
    "ComparativeDomain",
    "ComparativeRelation",
    "Comparator",
    "CompoundConsistencyDomain",
    "CompoundConsistencyRelation",
    "ConsistencyDomain",
    "ConsistencyRelation",
    "GroupOverride",
    "NumericBound",
    "NumericCase",
    "NumericComparison",
    "NumericConstraintRelation",
    "NumericDomain",
    "NumericInputs",
    "NumericInputsCase",
    "NumericMember",
    "NumericProblem",
    "NumericResolution",
    "NumericRounded",
    "NumericSelector",
    "NumericTerm",
    "OperandProblem",
    "OperandProblemReason",
    "OrdinaryComparator",
    "PairOutcome",
    "PairResolution",
    "RatioComparator",
    "ReportedCountCase",
    "ReportedCountComparator",
    "ReportedCountDomain",
    "ReportedCountMember",
    "ReportedCountPredicate",
    "ReportedCountProblem",
    "ReportedCountRelation",
    "ReportedCountResolution",
    "ReportedCountSelector",
    "ReportedPairing",
    "id_outcome",
    "pair_outcome",
]

_PACKAGE: Final[str] = "aratest.catalog.reported"

_LAZY_EXPORTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "CellPair": f"{_PACKAGE}._cases",
        "ReportedCountCase": f"{_PACKAGE}._count_models",
        "ReportedCountComparator": f"{_PACKAGE}._count_models",
        "ReportedCountDomain": f"{_PACKAGE}._count_models",
        "ReportedCountMember": f"{_PACKAGE}._count_models",
        "ReportedCountPredicate": f"{_PACKAGE}._count_models",
        "ReportedCountProblem": f"{_PACKAGE}._count_models",
        "ReportedCountResolution": f"{_PACKAGE}._count_models",
        "ReportedCountSelector": f"{_PACKAGE}._count_models",
        "BestBaselineConsistencyDomain": f"{_PACKAGE}._domains",
        "ComparativeDomain": f"{_PACKAGE}._domains",
        "Comparator": f"{_PACKAGE}._domains",
        "CompoundConsistencyDomain": f"{_PACKAGE}._domains",
        "ConsistencyDomain": f"{_PACKAGE}._domains",
        "GroupOverride": f"{_PACKAGE}._domains",
        "OrdinaryComparator": f"{_PACKAGE}._domains",
        "RatioComparator": f"{_PACKAGE}._domains",
        "PairOutcome": f"{_PACKAGE}._gate",
        "id_outcome": f"{_PACKAGE}._gate",
        "pair_outcome": f"{_PACKAGE}._gate",
        "NumericBound": f"{_PACKAGE}._numeric_models",
        "NumericCase": f"{_PACKAGE}._numeric_models",
        "NumericComparison": f"{_PACKAGE}._numeric_models",
        "NumericDomain": f"{_PACKAGE}._numeric_models",
        "NumericInputs": f"{_PACKAGE}._numeric_models",
        "NumericInputsCase": f"{_PACKAGE}._numeric_models",
        "NumericMember": f"{_PACKAGE}._numeric_models",
        "NumericProblem": f"{_PACKAGE}._numeric_models",
        "NumericResolution": f"{_PACKAGE}._numeric_models",
        "NumericRounded": f"{_PACKAGE}._numeric_models",
        "NumericSelector": f"{_PACKAGE}._numeric_models",
        "NumericTerm": f"{_PACKAGE}._numeric_models",
        "CaseOutsideDomain": f"{_PACKAGE}._pairing",
        "OperandProblem": f"{_PACKAGE}._pairing",
        "OperandProblemReason": f"{_PACKAGE}._pairing",
        "PairResolution": f"{_PACKAGE}._pairing",
        "ReportedPairing": f"{_PACKAGE}._pairing",
        "BEST_BASELINE_CONSISTENCY": f"{_PACKAGE}.best_baseline",
        "BestBaselineConsistencyRelation": f"{_PACKAGE}.best_baseline",
        "COMPARATIVE": f"{_PACKAGE}.comparative",
        "ComparativeRelation": f"{_PACKAGE}.comparative",
        "COMPOUND_CONSISTENCY": f"{_PACKAGE}.compound",
        "CompoundConsistencyRelation": f"{_PACKAGE}.compound",
        "CONSISTENCY": f"{_PACKAGE}.consistency",
        "ConsistencyRelation": f"{_PACKAGE}.consistency",
        "REPORTED_COUNT": f"{_PACKAGE}.count",
        "ReportedCountRelation": f"{_PACKAGE}.count",
        "NUMERIC_CONSTRAINT": f"{_PACKAGE}.numeric",
        "NumericConstraintRelation": f"{_PACKAGE}.numeric",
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
