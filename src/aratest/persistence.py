"""Canonical encoding, hashing, and durable exclusive file publication.

These primitives are deliberately model-agnostic.  Engine journals and replay state
share this implementation so hash and publication behavior cannot drift
between them.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import stat
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Final

from pydantic import BaseModel

__all__ = (
    "atomic_publish_exclusive",
    "canonical_json_bytes",
    "canonical_model_digest",
    "durable_fsync",
    "fsync_directory",
    "sha256_digest",
)

_FSYNC_ENV_FLAG: Final = "DISSCLAIMER_FSYNC"


def durable_fsync(descriptor: int) -> None:
    """Issue an fsync durability barrier unless the test-only gate disables it."""

    if os.environ.get(_FSYNC_ENV_FLAG, "1") != "0":
        os.fsync(descriptor)


def _check_jsonable(value: object, where: str) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite float at {where}: {value!r}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _check_jsonable(item, f"{where}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(
                    f"mapping key at {where} must be a string, got {type(key).__name__}"
                )
            _check_jsonable(item, f"{where}.{key}")
        return
    raise TypeError(f"value at {where} is not JSON-serializable: {type(value).__name__}")


def canonical_json_bytes(value: object) -> bytes:
    """Return the one strict canonical JSON encoding used for digest preimages."""

    _check_jsonable(value, "$")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def sha256_digest(payload: bytes) -> str:
    """Return a lowercase SHA-256 digest for immutable bytes."""

    if not isinstance(payload, bytes):
        raise TypeError("payload must be bytes")
    return hashlib.sha256(payload).hexdigest()


def canonical_model_digest(model: BaseModel) -> str:
    """Hash a Pydantic model's validated JSON representation."""

    if not isinstance(model, BaseModel):
        raise TypeError("model must be a pydantic BaseModel")
    return sha256_digest(canonical_json_bytes(model.model_dump(mode="json")))


def fsync_directory(
    directory: Path | int,
    *,
    _durability_barrier: Callable[[int], None] | None = None,
) -> None:
    """Durably synchronize a directory handle without following a leaf symlink."""

    durability_barrier = durable_fsync if _durability_barrier is None else _durability_barrier
    if isinstance(directory, int):
        durability_barrier(directory)
        return
    descriptor = os.open(
        directory,
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        durability_barrier(descriptor)
    finally:
        os.close(descriptor)


def _regular_identity(
    metadata: os.stat_result,
) -> tuple[int, int, int, int, int, int, int, int]:
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError("publication path must name a regular file")
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_uid,
        metadata.st_gid,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def atomic_publish_exclusive(
    path: Path,
    payload: bytes,
    *,
    directory_fd: int | None = None,
    validate_linked: Callable[[], None] | None = None,
    _durability_barrier: Callable[[int], None] | None = None,
    _directory_barrier: Callable[[Path | int], None] | None = None,
) -> None:
    """Fsync and atomically publish ``payload`` without replacing an existing path."""

    if not isinstance(path, Path):
        raise TypeError("path must be a pathlib.Path")
    if not isinstance(payload, bytes):
        raise TypeError("payload must be bytes")
    durability_barrier = durable_fsync if _durability_barrier is None else _durability_barrier
    directory_barrier = fsync_directory if _directory_barrier is None else _directory_barrier
    owns_directory_fd = directory_fd is None
    expected_identity: tuple[int, int] | None = None
    if directory_fd is None:
        parent = path.parent
        try:
            resolved_parent = parent.resolve(strict=True)
            expected = resolved_parent.stat()
            expected_identity = expected.st_dev, expected.st_ino
            directory_fd = os.open(
                resolved_parent,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
            )
        except NotADirectoryError as error:
            raise FileNotFoundError(f"parent directory does not exist: {parent}") from error
    try:
        opened = os.fstat(directory_fd)
        if not stat.S_ISDIR(opened.st_mode):
            raise FileNotFoundError("publication handle is not a directory")
        if expected_identity is not None and expected_identity != (opened.st_dev, opened.st_ino):
            raise OSError(f"parent directory changed while opening: {path.parent}")
        temporary_name = ""
        temporary_fd: int | None = None
        for _ in range(100):
            temporary_name = f".{path.name}.{secrets.token_hex(8)}.tmp"
            try:
                temporary_fd = os.open(
                    temporary_name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                    dir_fd=directory_fd,
                )
                break
            except FileExistsError:
                continue
        if temporary_fd is None:
            raise FileExistsError("cannot allocate exclusive temporary file")

        destination_linked = False
        publication_succeeded = False
        temporary_unlinked = False
        try:
            with os.fdopen(temporary_fd, "wb", closefd=False) as handle:
                handle.write(payload)
                handle.flush()
                durability_barrier(handle.fileno())
            owned_before_link = os.fstat(temporary_fd)
            named_before_link = os.stat(
                temporary_name,
                dir_fd=directory_fd,
                follow_symlinks=False,
            )
            if (
                owned_before_link.st_nlink != 1
                or named_before_link.st_nlink != 1
                or _regular_identity(named_before_link) != _regular_identity(owned_before_link)
            ):
                raise ValueError("temporary file identity changed before publication")
            os.link(
                temporary_name,
                path.name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
            destination_linked = True
            owned_after_link = os.fstat(temporary_fd)
            destination = os.stat(
                path.name,
                dir_fd=directory_fd,
                follow_symlinks=False,
            )
            if (
                owned_after_link.st_nlink != 2
                or destination.st_nlink != 2
                or _regular_identity(destination) != _regular_identity(owned_after_link)
            ):
                raise ValueError("temporary file identity changed during publication")
            if validate_linked is not None:
                validate_linked()
            directory_barrier(directory_fd)
            publication_succeeded = True
            with suppress(OSError):
                named_for_cleanup = os.stat(
                    temporary_name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )
                owned_for_cleanup = os.fstat(temporary_fd)
                if (
                    named_for_cleanup.st_dev,
                    named_for_cleanup.st_ino,
                ) == (
                    owned_for_cleanup.st_dev,
                    owned_for_cleanup.st_ino,
                ):
                    os.unlink(temporary_name, dir_fd=directory_fd)
                    temporary_unlinked = True
                    directory_barrier(directory_fd)
        except BaseException as publish_error:
            if destination_linked and not publication_succeeded:
                try:
                    rollback_candidate = os.stat(
                        path.name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    rollback_candidate = None
                try:
                    named_for_rollback = os.stat(
                        temporary_name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    named_for_rollback = None
                owned_for_rollback = os.fstat(temporary_fd)
                rollback_identity = (
                    (
                        rollback_candidate.st_dev,
                        rollback_candidate.st_ino,
                    )
                    if rollback_candidate is not None
                    else None
                )
                owned_identity = owned_for_rollback.st_dev, owned_for_rollback.st_ino
                named_identity = (
                    (
                        named_for_rollback.st_dev,
                        named_for_rollback.st_ino,
                    )
                    if named_for_rollback is not None
                    else None
                )
                if rollback_identity is not None and rollback_identity in {
                    owned_identity,
                    named_identity,
                }:
                    try:
                        os.unlink(path.name, dir_fd=directory_fd)
                    except BaseException as rollback_error:
                        raise rollback_error from publish_error
                    with suppress(OSError):
                        directory_barrier(directory_fd)
            raise
        finally:
            if not publication_succeeded and not temporary_unlinked:
                try:
                    named_for_cleanup = os.stat(
                        temporary_name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    pass
                else:
                    owned_for_cleanup = os.fstat(temporary_fd)
                    if (
                        named_for_cleanup.st_dev,
                        named_for_cleanup.st_ino,
                    ) == (
                        owned_for_cleanup.st_dev,
                        owned_for_cleanup.st_ino,
                    ):
                        with suppress(OSError):
                            os.unlink(temporary_name, dir_fd=directory_fd)
                            directory_barrier(directory_fd)
            os.close(temporary_fd)
    finally:
        if owns_directory_fd:
            os.close(directory_fd)
