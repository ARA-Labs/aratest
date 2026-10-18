"""Read an ARA into the claim model: its claims, declarations, and evidence.

The evidence map and labels say how each evidence file's parsed axes become a
metric and canonical coordinates; `read_measurements` turns the listed files
into a `MeasurementSet`. `spec.yaml` v7 (`SpecFile`) composes both with the
properties that test each claim, and `AraArtifact` loads an ARA directory as
the artifact those declarations are bound against. `check_spec` reports every
declared property that would not bind.

The submodule `aratest.ara.digest` holds the ARA source digest over an ARA's
claims file and evidence tables; this package does not import it.
"""

from aratest.ara.artifact import AraArtifact, AraClaimText
from aratest.ara.check import SpecCheckProblem, SpecCheckReason, check_spec
from aratest.ara.evidence_map import (
    METRIC_LABELS,
    EvidenceEntry,
    EvidenceLayout,
    EvidenceMap,
    EvidencePath,
    EvidenceSourceKind,
    HeaderAxis,
    InlineCodeScalarSource,
    Labels,
    MetricFromAxis,
    MetricName,
    SchemaHeader,
    StackedHeaderLayout,
    source_kind,
)
from aratest.ara.measurements import (
    EvidenceMapError,
    EvidenceProblem,
    EvidenceProblemReason,
    MeasurementRead,
    SkippedCells,
    read_measurements,
)
from aratest.ara.spec import (
    ClaimSpec,
    PropertySpec,
    SpecError,
    SpecErrorReason,
    SpecFile,
    SpecProblem,
    load_spec,
    parse_spec,
)

__all__ = [
    "METRIC_LABELS",
    "AraArtifact",
    "AraClaimText",
    "ClaimSpec",
    "EvidenceEntry",
    "EvidenceLayout",
    "EvidenceMap",
    "EvidenceMapError",
    "EvidencePath",
    "EvidenceProblem",
    "EvidenceProblemReason",
    "EvidenceSourceKind",
    "HeaderAxis",
    "InlineCodeScalarSource",
    "Labels",
    "MeasurementRead",
    "MetricFromAxis",
    "MetricName",
    "PropertySpec",
    "SchemaHeader",
    "SkippedCells",
    "SpecCheckProblem",
    "SpecCheckReason",
    "SpecError",
    "SpecErrorReason",
    "SpecFile",
    "SpecProblem",
    "StackedHeaderLayout",
    "check_spec",
    "load_spec",
    "parse_spec",
    "read_measurements",
    "source_kind",
]
