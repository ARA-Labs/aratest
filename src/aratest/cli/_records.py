"""Where `aratest test` saves the record of a violated claim, and how the file is named."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Final

from aratest.claims import ClaimResult
from aratest.persistence import canonical_model_digest
from aratest.records import merge_records, save_record

DEFAULT_RECORDS_DIR: Final[Path] = Path(".aratest") / "records"
"""Where records go by default, relative to the current directory."""


class RecordWriteError(Exception):
    """A record could not be written; the check outcomes it would hold stand."""

    def __init__(self, claim_id: str, path: Path, cause: OSError) -> None:
        super().__init__(
            f"cannot write the record of claim {claim_id!r} to {path}: {cause.strerror or cause}"
        )
        self.claim_id = claim_id
        self.path = path


def save_claim_record(claim_id: str, results: Sequence[ClaimResult], records_dir: Path) -> Path:
    """Save the checks of `results` as one record in `records_dir`, and return its path.

    `results` are the executed property checks of one claim, in declaration
    order; at least one is required. The file is named by the SHA-256 of
    the record's canonical JSON, so the same failure found twice is one
    file, and claim IDs and kinds never reach a file name. `records_dir` is
    created when missing. Raise `RecordWriteError` when anything cannot be
    written.
    """

    first, *rest = (result.record for result in results)
    record = merge_records(first, *rest)
    path = records_dir / f"{canonical_model_digest(record)}.json"
    try:
        records_dir.mkdir(parents=True, exist_ok=True)
        save_record(record, path)
    except OSError as cause:
        raise RecordWriteError(claim_id, path, cause) from cause
    return path
