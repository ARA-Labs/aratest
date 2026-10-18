"""The claim model: declarations, relations, outcomes, and the evidence schema,
with case batches, the versioned check record, `bind` and `check`, the
`Accumulator` that checks batches arriving one at a time, how a
claim's property outcomes combine (`claim_standing`), the relation source
digest, the `aratest.relations` entry-point routing, and the
`ReportedRelation` capability of a relation that resolves its cases from
reported measurements (`is_reported_relation` recognizes it).
`check_relation_laws` searches a relation's monoid for a law violation with
Hypothesis.

This package is the bottom layer of `aratest`; it imports no other `aratest`
package or module except the dependency-free `aratest._entry_points` loader.
"""

from collections.abc import Mapping
from importlib import import_module
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from aratest._entry_points import (
    DuplicateEntryPointError,
    EntryPointError,
    EntryPointLoadError,
    EntryPointMetadataError,
    EntryPointRef,
    EntryPointTargetError,
)
from aratest.claims._accumulate import Accumulator, DuplicateCase
from aratest.claims._artifact import (
    Artifact,
    ClaimText,
    DeclaringArtifact,
    MeasuredArtifact,
    UnknownClaim,
)
from aratest.claims._bind import (
    BindingError,
    BoundClaim,
    DeclarationError,
    MissingEvidence,
    bind,
    check,
)
from aratest.claims._binding import Binding
from aratest.claims._cases import (
    Case,
    CaseBatch,
    CaseModelMismatch,
    CaseSchemaError,
    CaseSchemaMismatch,
    Coverage,
    SavedCase,
    SavedCaseBatch,
    SchemaRef,
    schema_ref_of,
)
from aratest.claims._declaration import Declaration, DomainData, Provenance
from aratest.claims._evidence import (
    Measurement,
    MeasurementSet,
    ObservedCount,
    SourceKind,
    SourceQualification,
    SourceRef,
    Spread,
    SpreadKind,
)
from aratest.claims._family_binding import FamilyBinding
from aratest.claims._memory import InMemoryArtifact, MemoryClaim
from aratest.claims._outcomes import (
    Decided,
    Holds,
    Inconclusive,
    NoVerdict,
    NoVerdictReason,
    NoVerdictStage,
    Outcome,
    Refinement,
    RelationOutcome,
    Violated,
    Witness,
    no_verdict_stage,
)
from aratest.claims._policy import (
    Feedback,
    Recommendation,
    RecommendedAction,
    StatusPolicy,
    feedback_for,
)
from aratest.claims._record import (
    BoundInputs,
    CheckRecord,
    CheckRecordFormatVersion,
    PropertyCheck,
    RelationIdentity,
    SavedBinding,
)
from aratest.claims._registry import (
    PENDING_KINDS,
    RELATION_ENTRY_POINT_GROUP,
    DuplicateRelationKind,
    Pending,
    PendingKind,
    RelationContractError,
    RelationRegistry,
    Unclassified,
)
from aratest.claims._relation import Monoidal, MonoidalRelation, Relation, monoidal_fold
from aratest.claims._reported import (
    ReportedProblem,
    ReportedRelation,
    ReportedResolution,
    is_reported_relation,
)
from aratest.claims._result import ClaimResult
from aratest.claims._source_digest import RelationDigestError, relation_source_digest
from aratest.claims._standing import ClaimStanding, claim_standing

if TYPE_CHECKING:
    from aratest.claims._laws import RelationLaw, RelationLawError, check_relation_laws

__all__ = [
    "PENDING_KINDS",
    "RELATION_ENTRY_POINT_GROUP",
    "Accumulator",
    "Artifact",
    "Binding",
    "BindingError",
    "BoundClaim",
    "BoundInputs",
    "Case",
    "CaseBatch",
    "CaseModelMismatch",
    "CaseSchemaError",
    "CaseSchemaMismatch",
    "CheckRecord",
    "CheckRecordFormatVersion",
    "ClaimResult",
    "ClaimStanding",
    "ClaimText",
    "Coverage",
    "Decided",
    "Declaration",
    "DeclarationError",
    "DeclaringArtifact",
    "DomainData",
    "DuplicateCase",
    "DuplicateEntryPointError",
    "DuplicateRelationKind",
    "EntryPointError",
    "EntryPointLoadError",
    "EntryPointMetadataError",
    "EntryPointRef",
    "EntryPointTargetError",
    "FamilyBinding",
    "Feedback",
    "Holds",
    "InMemoryArtifact",
    "Inconclusive",
    "MeasuredArtifact",
    "Measurement",
    "MeasurementSet",
    "MemoryClaim",
    "MissingEvidence",
    "Monoidal",
    "MonoidalRelation",
    "NoVerdict",
    "NoVerdictReason",
    "NoVerdictStage",
    "ObservedCount",
    "Outcome",
    "Pending",
    "PendingKind",
    "PropertyCheck",
    "Provenance",
    "Recommendation",
    "RecommendedAction",
    "Refinement",
    "Relation",
    "RelationContractError",
    "RelationDigestError",
    "RelationIdentity",
    "RelationLaw",
    "RelationLawError",
    "RelationOutcome",
    "RelationRegistry",
    "ReportedProblem",
    "ReportedRelation",
    "ReportedResolution",
    "SavedBinding",
    "SavedCase",
    "SavedCaseBatch",
    "SchemaRef",
    "SourceKind",
    "SourceQualification",
    "SourceRef",
    "Spread",
    "SpreadKind",
    "StatusPolicy",
    "Unclassified",
    "UnknownClaim",
    "Violated",
    "Witness",
    "bind",
    "check",
    "check_relation_laws",
    "claim_standing",
    "feedback_for",
    "is_reported_relation",
    "monoidal_fold",
    "no_verdict_stage",
    "relation_source_digest",
    "schema_ref_of",
]

# The Hypothesis helper is loaded on first access (PEP 562), so importing this
# package does not import Hypothesis. The map holds module names as strings:
# a static import, even inside `__getattr__`, would join the source digest
# closure of every relation that imports this package.
_LAZY_EXPORTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "RelationLaw": "aratest.claims._laws",
        "RelationLawError": "aratest.claims._laws",
        "check_relation_laws": "aratest.claims._laws",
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
