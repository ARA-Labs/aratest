"""Errors and warnings for reading, merging, and replaying check records."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aratest.records._replay import Incompatibility


class RecordFormatError(ValueError):
    """A record file is not a valid `CheckRecord`.

    The text is not UTF-8, not strict JSON (a repeated key or a non-finite
    constant counts), not a JSON object, has a missing or malformed
    `format_version`, or does not validate as a record. `path` names the
    file and `detail` says what is wrong; a validation error is chained as
    the cause.
    """

    def __init__(self, path: Path, detail: str) -> None:
        super().__init__(f"{path}: not a valid check record: {detail}")
        self.path = path
        self.detail = detail


class RecordVersionError(ValueError):
    """A record has a format version this package does not read, or records disagree on it.

    `found` lists the versions involved and `supported` the versions this
    package reads. `path` names the file when one was being loaded.
    """

    def __init__(
        self,
        found: Sequence[int],
        supported: Sequence[int],
        *,
        path: Path | None = None,
    ) -> None:
        versions = ", ".join(str(version) for version in found)
        readable = ", ".join(str(version) for version in supported)
        where = "" if path is None else f"{path}: "
        if len(set(found)) > 1:
            message = f"{where}records with different format versions ({versions}) cannot be merged"
        else:
            message = (
                f"{where}check record format version {versions} is not supported "
                f"(this package reads {readable})"
            )
        super().__init__(message)
        self.found = tuple(found)
        self.supported = tuple(supported)
        self.path = path


class ReplayCompatibilityError(Exception):
    """Some checks of a record cannot be replayed by the supplied relations; none was run.

    `incompatibilities` lists every check that failed, in record order.
    """

    def __init__(self, incompatibilities: Sequence[Incompatibility]) -> None:
        lines = "; ".join(
            f"check {item.check_index} ({item.claim_id}, {item.kind}): {item.reason}"
            for item in incompatibilities
        )
        super().__init__(f"the record cannot be replayed: {lines}")
        self.incompatibilities = tuple(incompatibilities)


class RelationDriftWarning(UserWarning):
    """A relation's source digest differs from the recorded one under the same version.

    Replay still runs the check. The recomputed result carries
    `current_digest`; `recorded_digest` is `None` when the record holds no
    digest. The warning is a drift alarm, not a trust decision: the relation
    that runs is the installed one the caller supplied.
    """

    def __init__(
        self, kind: str, version: str, recorded_digest: str | None, current_digest: str
    ) -> None:
        super().__init__(
            f"relation {kind!r} version {version!r} has source digest {current_digest}, "
            f"but the record was made with {recorded_digest or 'no recorded digest'}; "
            "replaying with the installed source"
        )
        self.kind = kind
        self.version = version
        self.recorded_digest = recorded_digest
        self.current_digest = current_digest
