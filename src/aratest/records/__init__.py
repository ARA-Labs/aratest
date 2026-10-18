"""Saved check records: write, read, merge, and replay them.

A `CheckRecord` holds every input needed to recheck a property. Saving and
loading are plain JSON files; `replay` reruns each saved check with the
relations the caller supplies and reports the recomputed result next to the
recorded one. The record models live in `aratest.claims`, because a
`ClaimResult` holds its record; they are re-exported here. So is
`load_cases`, which reads an experiment report into a case batch; it lives in
`aratest.experiments`.
"""

from aratest.claims import CheckRecord, CheckRecordFormatVersion
from aratest.experiments import load_cases
from aratest.records._errors import (
    RecordFormatError,
    RecordVersionError,
    RelationDriftWarning,
    ReplayCompatibilityError,
)
from aratest.records._files import (
    SUPPORTED_FORMAT_VERSIONS,
    load_record,
    merge_records,
    save_record,
)
from aratest.records._replay import (
    Incompatibility,
    IncompatibilityReason,
    ReplayEntry,
    ReplayReport,
    replay,
)

__all__ = [
    "SUPPORTED_FORMAT_VERSIONS",
    "CheckRecord",
    "CheckRecordFormatVersion",
    "Incompatibility",
    "IncompatibilityReason",
    "RecordFormatError",
    "RecordVersionError",
    "RelationDriftWarning",
    "ReplayCompatibilityError",
    "ReplayEntry",
    "ReplayReport",
    "load_cases",
    "load_record",
    "merge_records",
    "replay",
    "save_record",
]
