"""Tests for the persistence primitives and the ARA source digest.

Covers the public primitives in `aratest.persistence` (canonical JSON bytes
and exclusive atomic publication) and `aratest.ara.digest` (ARA source-file
selection, framed source digests, covered-location checks, and path-alias
detection).
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from aratest.ara.digest import (
    artifact_source_paths,
    compute_ara_digest,
    names_digest_covered_location,
    paths_alias,
)
from aratest.persistence import atomic_publish_exclusive, canonical_json_bytes


@contextmanager
def _directory() -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as directory:
        yield Path(directory)


def _write_ara(root: Path) -> Path:
    """A small ARA with a claims file, an evidence index, a table, and an uncovered file."""

    (root / "logic").mkdir(parents=True)
    (root / "logic" / "claims.md").write_text("## C01: claim\n", encoding="utf-8")
    tables = root / "evidence" / "tables"
    tables.mkdir(parents=True)
    (root / "evidence" / "README.md").write_text(
        "[main](tables/main_results.md)\n", encoding="utf-8"
    )
    (tables / "main_results.md").write_text("| k | a |\n|---|---|\n| 1 | 2 |\n", encoding="utf-8")
    (root / "audit_plan.json").write_text("{}", encoding="utf-8")
    return root


def _supports_symlinks() -> bool:
    with _directory() as directory:
        try:
            os.symlink(directory / "target", directory / "link")
        except OSError:
            return False
    return True


def _supports_hardlinks() -> bool:
    with _directory() as directory:
        try:
            source = directory / "source"
            source.write_bytes(b"x")
            os.link(source, directory / "linked")
        except OSError:
            return False
    return True


# --------------------------------------------------------------------------
# canonical_json_bytes
# --------------------------------------------------------------------------


def test_canonical_json_bytes_are_compact_sorted_utf8() -> None:
    value = {"z": "café", "a": [2, 1, True]}
    assert canonical_json_bytes(value) == b'{"a":[2,1,true],"z":"caf\xc3\xa9"}'


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_canonical_json_bytes_reject_non_finite_floats(bad: float) -> None:
    with pytest.raises(ValueError):
        canonical_json_bytes({"nested": [bad]})


@pytest.mark.parametrize("bad", [b"bytes", {"a set"}, frozenset(), object()])
def test_canonical_json_bytes_reject_non_serializable_values(bad: object) -> None:
    with pytest.raises(TypeError):
        canonical_json_bytes({"value": bad})


def test_canonical_json_bytes_reject_non_string_mapping_keys() -> None:
    with pytest.raises(TypeError):
        canonical_json_bytes({1: "one"})


# --------------------------------------------------------------------------
# artifact_source_paths / compute_ara_digest
# --------------------------------------------------------------------------


def test_artifact_source_paths_select_covered_files_sorted() -> None:
    with _directory() as root:
        ara = _write_ara(root / "ara")
        (ara / "evidence" / "tables" / "notes.txt").write_text("x", encoding="utf-8")
        (ara / "evidence" / "tables" / "broken.md").write_text("not a table", encoding="utf-8")

        relatives = [path.relative_to(ara).as_posix() for path in artifact_source_paths(ara)]

    assert relatives == [
        "evidence/README.md",
        "evidence/tables/broken.md",
        "evidence/tables/main_results.md",
        "logic/claims.md",
    ]


def test_artifact_source_paths_tolerate_missing_evidence_readme() -> None:
    with _directory() as root:
        (root / "logic").mkdir()
        (root / "logic" / "claims.md").write_text("# claims\n", encoding="utf-8")
        relatives = [path.relative_to(root).as_posix() for path in artifact_source_paths(root)]
    assert relatives == ["logic/claims.md"]


def test_ara_digest_covers_content_and_paths_only() -> None:
    with _directory() as root:
        ara = _write_ara(root / "ara")
        before = compute_ara_digest(ara)
        assert compute_ara_digest(ara) == before

        (ara / "audit_plan.json").write_text("changed", encoding="utf-8")
        assert compute_ara_digest(ara) == before

        tables = ara / "evidence" / "tables"
        (tables / "main_results.md").rename(tables / "renamed_results.md")
        renamed = compute_ara_digest(ara)
        assert renamed != before

        claims = ara / "logic" / "claims.md"
        claims.write_text(claims.read_text(encoding="utf-8") + "\nextra\n", encoding="utf-8")
        assert compute_ara_digest(ara) != renamed


def _minimal_ara(root: Path, table_name: str, table_content: bytes) -> Path:
    (root / "logic").mkdir(parents=True)
    (root / "logic" / "claims.md").write_bytes(b"# claims\n")
    tables = root / "evidence" / "tables"
    tables.mkdir(parents=True)
    (tables / table_name).write_bytes(table_content)
    return root


def test_ara_digest_framing_separates_path_and_content_lengths() -> None:
    """Length framing makes ("ab", "c") and ("a", "bc") distinct preimages."""

    with _directory() as root:
        left = _minimal_ara(root / "left", "ab.md", b"c")
        right = _minimal_ara(root / "right", "a.md", b"bc")
        assert compute_ara_digest(left) != compute_ara_digest(right)


# --------------------------------------------------------------------------
# names_digest_covered_location
# --------------------------------------------------------------------------


def test_names_digest_covered_location_catches_prospective_paths() -> None:
    with _directory() as root:
        ara = root / "ara"
        (ara / "evidence" / "tables" / "nested").mkdir(parents=True)
        (ara / "logic").mkdir()
        assert names_digest_covered_location(ara, ara / "logic" / "claims.md")
        assert names_digest_covered_location(ara, ara / "evidence" / "README.md")
        assert names_digest_covered_location(ara, ara / "evidence" / "tables" / "new_table.md")

        assert not names_digest_covered_location(ara, ara / "evidence" / "report.md")
        assert not names_digest_covered_location(ara, ara / "evidence" / "tables" / "notes.txt")
        assert not names_digest_covered_location(
            ara, ara / "evidence" / "tables" / "nested" / "table.md"
        )
        assert not names_digest_covered_location(ara, root / "outside" / "claims.md")


# --------------------------------------------------------------------------
# paths_alias
# --------------------------------------------------------------------------


def test_paths_alias_detects_resolve_aliases_and_rejects_distinct_paths() -> None:
    with _directory() as root:
        target = root / "out.json"
        assert paths_alias(target, root / "." / "out.json") is True
        assert paths_alias(target, target.resolve()) is True

        left = root / "left.json"
        right = root / "right.json"
        left.write_bytes(b"x")
        right.write_bytes(b"x")
        assert paths_alias(left, right) is False
        assert paths_alias(root / "missing-a", root / "missing-b") is False


@pytest.mark.skipif(not _supports_symlinks(), reason="platform cannot create symlinks")
def test_paths_alias_detects_symlinks() -> None:
    with _directory() as root:
        target = root / "target.json"
        target.write_bytes(b"x")
        link = root / "link.json"
        os.symlink(target, link)
        assert paths_alias(link, target) is True


@pytest.mark.skipif(not _supports_hardlinks(), reason="platform cannot create hard links")
def test_paths_alias_detects_hard_links() -> None:
    with _directory() as root:
        target = root / "target.json"
        target.write_bytes(b"x")
        linked = root / "linked.json"
        os.link(target, linked)
        assert paths_alias(linked, target) is True


# --------------------------------------------------------------------------
# atomic_publish_exclusive
# --------------------------------------------------------------------------


def test_atomic_publish_exclusive_writes_exact_payload_without_residue() -> None:
    with _directory() as root:
        target = root / "plan.json"
        payload = canonical_json_bytes({"b": [1, 2], "a": "café"}) + b"\n"
        atomic_publish_exclusive(target, payload)
        assert target.read_bytes() == payload
        assert json.loads(target.read_text(encoding="utf-8")) == {"a": "café", "b": [1, 2]}
        assert list(root.iterdir()) == [target]


def test_atomic_publish_exclusive_refuses_an_existing_path_and_leaves_it_unchanged() -> None:
    with _directory() as root:
        target = root / "out.json"
        atomic_publish_exclusive(target, b"old")
        with pytest.raises(FileExistsError):
            atomic_publish_exclusive(target, b"new")
        assert target.read_bytes() == b"old"
        assert list(root.iterdir()) == [target]


def test_atomic_publish_exclusive_requires_existing_parent() -> None:
    with _directory() as root, pytest.raises(FileNotFoundError):
        atomic_publish_exclusive(root / "missing" / "out.json", b"x")


@pytest.mark.skipif(not _supports_symlinks(), reason="platform cannot create symlinks")
def test_atomic_publish_exclusive_uses_retained_directory_after_path_swap() -> None:
    with _directory() as root:
        parent = root / "parent"
        parent.mkdir()
        retained = root / "retained"
        outside = root / "outside"
        outside.mkdir()
        directory_fd = os.open(
            parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            parent.rename(retained)
            parent.symlink_to(outside, target_is_directory=True)
            atomic_publish_exclusive(parent / "out.json", b"trusted\n", directory_fd=directory_fd)
        finally:
            os.close(directory_fd)

        assert (retained / "out.json").read_bytes() == b"trusted\n"
        assert tuple(outside.iterdir()) == ()
