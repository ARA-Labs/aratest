"""The Stage-1 ARA source digest and the path checks that protect it.

The digest covers an ARA's claims file, its evidence index, and its evidence
tables. `names_digest_covered_location` and `paths_alias` let writers refuse
outputs that would land on a covered file and silently change the digest.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Final, Literal

__all__ = [
    "FrameByteOrder",
    "artifact_source_paths",
    "compute_ara_digest",
    "names_digest_covered_location",
    "paths_alias",
]

# The exact files the ARA source digest covers: the claims file,
# the evidence index when present, and every evidence table — including tables
# that later fail parsing, since their bytes still affect compilation attempts.
_CLAIMS_RELATIVE_PATH: Final[Path] = Path("logic") / "claims.md"
_EVIDENCE_README_RELATIVE_PATH: Final[Path] = Path("evidence") / "README.md"
_TABLES_RELATIVE_DIR: Final[Path] = Path("evidence") / "tables"

# Digest framing: integer lengths are unsigned 64-bit big-endian.
FrameByteOrder = Literal["little", "big"]
"""The byte order of a framed digest integer length."""

_FRAME_LENGTH_BYTES: Final[int] = 8
_FRAME_BYTE_ORDER: Final[FrameByteOrder] = "big"


def artifact_source_paths(ara_dir: Path) -> tuple[Path, ...]:
    """Return the digest-covered files of `ara_dir`, sorted by POSIX-relative path.

    Covers `logic/claims.md` (always), `evidence/README.md` when present, and
    every sorted `evidence/tables/*.md` file — including tables that later fail
    parsing. Returned paths are `ara_dir`-joined; callers needing the digest
    preimage use their POSIX-relative forms.
    """

    covered: list[Path] = [_CLAIMS_RELATIVE_PATH]
    if (ara_dir / _EVIDENCE_README_RELATIVE_PATH).is_file():
        covered.append(_EVIDENCE_README_RELATIVE_PATH)
    tables_dir = ara_dir / _TABLES_RELATIVE_DIR
    if tables_dir.is_dir():
        covered.extend(
            _TABLES_RELATIVE_DIR / table.name for table in sorted(tables_dir.glob("*.md"))
        )
    return tuple(ara_dir / relative for relative in sorted(covered, key=Path.as_posix))


def names_digest_covered_location(ara_dir: Path, candidate: Path) -> bool:
    """Return whether `candidate` resolves to a digest-covered location of `ara_dir`.

    Unlike `artifact_source_paths`, this does not require the file to exist:
    it catches *prospective* outputs that would become digest-covered once
    written — `logic/claims.md`, `evidence/README.md`, or a direct
    `evidence/tables/*.md` child — so publishing an output can never mutate
    or stale the ARA source digest as a side effect.
    """

    try:
        relative = candidate.resolve().relative_to(ara_dir.resolve())
    except ValueError:
        return False
    if relative in (_CLAIMS_RELATIVE_PATH, _EVIDENCE_README_RELATIVE_PATH):
        return True
    return relative.parent == _TABLES_RELATIVE_DIR and relative.suffix == ".md"


def compute_ara_digest(ara_dir: Path) -> str:
    """SHA-256 over the framed byte stream of `ara_dir`'s digest-covered files.

    For each sorted POSIX-relative path, the preimage appends the UTF-8 path
    length, the path bytes, the content length, and the content bytes; integer
    lengths use unsigned 64-bit big-endian encoding. The framing
    makes path/content boundaries unambiguous. Missing covered files (e.g. an
    ARA without `logic/claims.md`) fail loudly via `Path.read_bytes`.
    """

    hasher = hashlib.sha256()
    for path in artifact_source_paths(ara_dir):
        relative = path.relative_to(ara_dir).as_posix().encode("utf-8")
        content = path.read_bytes()
        hasher.update(len(relative).to_bytes(_FRAME_LENGTH_BYTES, _FRAME_BYTE_ORDER))
        hasher.update(relative)
        hasher.update(len(content).to_bytes(_FRAME_LENGTH_BYTES, _FRAME_BYTE_ORDER))
        hasher.update(content)
    return hasher.hexdigest()


def paths_alias(left: Path, right: Path) -> bool:
    """Return whether `left` and `right` name the same file.

    `resolve()` collapses ``./`` aliases and follows symlinks, but does not
    case-fold on POSIX (a case-variant alias bypasses it on case-insensitive
    filesystems) and cannot see hard links (distinct paths, same inode) —
    `os.path.samefile` compares inodes and covers both for existing paths.
    Mirrors the frozen `--records`/`--out` alias check in `cli.py`.
    """

    if left.resolve() == right.resolve():
        return True
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False
