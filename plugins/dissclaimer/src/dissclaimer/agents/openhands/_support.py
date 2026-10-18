"""Contained, bounded extraction of the model's files from an untrusted tar archive.

Everything in the archive was written by model-controlled code, so every
member is checked before anything is written: only regular files and
directories under canonical relative POSIX names are accepted, at most a
configured number of files and bytes, each destination at most once. Files
are written one by one with exclusive, no-follow opens, never with
`extractall`, and the byte limit is enforced on the bytes actually read as
well as on the sizes the archive declares. Extracted files are data: nothing
on the host imports or executes them.
"""

from __future__ import annotations

import hashlib
import os
import stat
import tarfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import IO, Final

from pydantic import BaseModel

_CHUNK: Final[int] = 1 << 16
_FILE_MODE: Final[int] = 0o600
_DIRECTORY_MODE: Final[int] = 0o700
_ESCAPES: Final[dict[str, str]] = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


def _unescape_for_screening(text: str) -> str:
    # Screen escaped credentials even in malformed or duplicate-key JSON.
    decoded: list[str] = []
    index = 0
    while index < len(text):
        character = text[index]
        if character == "\\" and index + 1 < len(text):
            escape = text[index + 1]
            if escape == "u" and index + 6 <= len(text):
                try:
                    codepoint = int(text[index + 2 : index + 6], 16)
                    character = chr(codepoint)
                except ValueError:
                    pass
                else:
                    if 0xD800 <= codepoint <= 0xDBFF and text[index + 6 : index + 8] == "\\u":
                        try:
                            low = int(text[index + 8 : index + 12], 16)
                        except ValueError:
                            low = 0
                        if 0xDC00 <= low <= 0xDFFF:
                            character = chr(0x10000 + ((codepoint - 0xD800) << 10) + low - 0xDC00)
                            index += 6
                    decoded.append(character)
                    index += 6
                    continue
            elif escape in _ESCAPES:
                decoded.append(_ESCAPES[escape])
                index += 2
                continue
        decoded.append(character)
        index += 1
    return "".join(decoded)


def _safe_raw(raw: bytes, forbidden: tuple[str, ...]) -> bool:
    secrets = tuple(secret for secret in forbidden if secret)
    if any(secret.encode("utf-8") in raw for secret in secrets):
        return False
    text = _unescape_for_screening(raw.decode("utf-8", errors="replace"))
    return not any(secret in text for secret in secrets)


def _text_credentials(forbidden: tuple[bytes, ...]) -> tuple[str, ...]:
    texts: list[str] = []
    for secret in forbidden:
        try:
            texts.append(secret.decode("utf-8"))
        except UnicodeDecodeError:
            # Binary patterns are still screened directly by _contains.
            continue
    return tuple(texts)


class ArchiveRejected(Exception):
    """An archive or one of its members breaks the containment or size rules.

    `detail` says why. Nothing outside the extraction destination is touched;
    what was written inside it is left for its owner to discard.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class ArchiveLimits(BaseModel, frozen=True, extra="forbid"):
    """The most files and extracted bytes one archive may hold."""

    max_files: int
    max_bytes: int


class ExtractedFile(BaseModel, frozen=True, extra="forbid"):
    """One extracted regular file: its relative POSIX path, size, and host-computed SHA-256."""

    path: str
    size: int
    sha256: str


def member_parts(name: str, *, strip_root: str | None) -> tuple[str, ...]:
    """The path segments of an archive member name, refusing any name that could escape.

    A name must be relative, use `/` separators only, hold no NUL, backslash,
    drive prefix, or empty, `.`, or `..` segment (one trailing `/` is allowed
    for a directory). With `strip_root`, the name must be `strip_root` itself
    or lie beneath it, and that first segment is removed.
    """

    if name == "" or "\x00" in name or "\\" in name:
        raise ArchiveRejected(f"member {name!r} is not a relative POSIX name")
    if name.startswith("/"):
        raise ArchiveRejected(f"member {name!r} is absolute")
    candidate = name.removesuffix("/")
    parts = tuple(candidate.split("/"))
    if any(part in ("", ".", "..") for part in parts):
        raise ArchiveRejected(f"member {name!r} has an empty, '.', or '..' segment")
    if len(parts[0]) >= 2 and parts[0][1] == ":":
        raise ArchiveRejected(f"member {name!r} has a drive prefix")
    if strip_root is None:
        return parts
    if parts[0] != strip_root:
        raise ArchiveRejected(f"member {name!r} is outside {strip_root!r}")
    return parts[1:]


def _contains(window: bytes, forbidden: Iterable[bytes]) -> bool:
    return any(secret in window for secret in forbidden)


def _require_real_directory(path: Path) -> None:
    status = path.lstat()
    if not stat.S_ISDIR(status.st_mode):
        raise ArchiveRejected(f"{path.name!r} is not a real directory")


def _make_directories(destination: Path, parts: tuple[str, ...]) -> Path:
    """`destination/parts...`, creating missing directories and refusing links on the way."""

    current = destination
    for part in parts:
        current = current / part
        try:
            os.mkdir(current, _DIRECTORY_MODE)
        except FileExistsError:
            _require_real_directory(current)
    return current


def _copy_member(
    source: IO[bytes],
    target: Path,
    *,
    declared: int,
    budget: int,
    forbidden: tuple[bytes, ...],
) -> tuple[int, str]:
    """Copy exactly `declared` bytes to the new file `target`; return the count and SHA-256."""

    descriptor = os.open(
        target,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        _FILE_MODE,
    )
    digest = hashlib.sha256()
    written = 0
    texts = _text_credentials(forbidden)
    overlap = max((len(secret) * 6 for secret in forbidden), default=0) + 12 if forbidden else 0
    tail = b""
    with os.fdopen(descriptor, "wb") as sink:
        while True:
            chunk = source.read(_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > declared or written > budget:
                raise ArchiveRejected(f"{target.name!r} holds more bytes than allowed")
            if forbidden and (
                _contains(tail + chunk, forbidden) or not _safe_raw(tail + chunk, texts)
            ):
                raise ArchiveRejected("a supporting file contains a credential")
            tail = (tail + chunk)[-overlap:] if overlap > 0 else b""
            digest.update(chunk)
            sink.write(chunk)
        sink.flush()
        os.fsync(sink.fileno())
    if written != declared:
        raise ArchiveRejected(f"{target.name!r} is truncated in the archive")
    return written, digest.hexdigest()


def extract_archive(
    archive: IO[bytes],
    destination: Path,
    limits: ArchiveLimits,
    *,
    strip_root: str | None = None,
    forbidden: tuple[bytes, ...] = (),
    reserved: frozenset[str] = frozenset(),
) -> tuple[ExtractedFile, ...]:
    """Extract the regular files of the uncompressed tar `archive` into `destination`.

    `destination` must be an existing, empty, real directory that the caller
    owns. Raise `ArchiveRejected` for a member whose name could escape (see
    `member_parts`), a member that is not a regular file or directory (a
    symlink, a hard link, a device, a FIFO), a destination named twice or
    beneath a file, more than `limits.max_files` files, more than
    `limits.max_bytes` bytes declared or read, a truncated member, a file
    whose content or name contains a `forbidden` byte string (UTF-8 credentials
    are also screened in JSON-escaped form), a member whose first
    segment (after `strip_root`) matches one of the `reserved` names in any
    letter case, whether a file, a directory, or anything beneath one, and an
    unreadable archive. Return the extracted files in archive order, with
    paths relative to `destination`.
    """

    _require_real_directory(destination)
    folded = frozenset(name.casefold() for name in reserved)
    if any(destination.iterdir()):
        raise ArchiveRejected("the extraction destination is not empty")
    files: list[ExtractedFile] = []
    claimed: dict[tuple[str, ...], bool] = {}
    total = 0
    try:
        with tarfile.open(fileobj=archive, mode="r|") as stream:
            for member in stream:
                parts = member_parts(member.name, strip_root=strip_root)
                try:
                    name_bytes = member.name.encode("utf-8")
                except UnicodeEncodeError as error:
                    raise ArchiveRejected("a member name is not valid UTF-8") from error
                if forbidden and (
                    _contains(name_bytes, forbidden)
                    or not _safe_raw(name_bytes, _text_credentials(forbidden))
                ):
                    raise ArchiveRejected("a member name contains a credential")
                if parts and parts[0].casefold() in folded:
                    raise ArchiveRejected(f"member {member.name!r} uses a reserved name")
                if member.isdir():
                    if parts and claimed.get(parts) is False:
                        raise ArchiveRejected(f"member {member.name!r} names a file as a directory")
                    if parts:
                        claimed[parts] = True
                        _make_directories(destination, parts)
                    continue
                if not member.isreg():
                    raise ArchiveRejected(
                        f"member {member.name!r} is not a regular file or a directory"
                    )
                if not parts:
                    raise ArchiveRejected(f"member {member.name!r} is the archive root as a file")
                if parts in claimed:
                    raise ArchiveRejected(f"member {member.name!r} names a destination twice")
                for depth in range(1, len(parts)):
                    if claimed.get(parts[:depth]) is False:
                        raise ArchiveRejected(f"member {member.name!r} lies beneath a file")
                if len(files) >= limits.max_files:
                    raise ArchiveRejected(f"the archive holds more than {limits.max_files} files")
                if member.size < 0 or total + member.size > limits.max_bytes:
                    raise ArchiveRejected(f"the archive holds more than {limits.max_bytes} bytes")
                claimed[parts] = False
                for depth in range(1, len(parts)):
                    claimed.setdefault(parts[:depth], True)
                parent = _make_directories(destination, parts[:-1])
                source = stream.extractfile(member)
                if source is None:
                    raise ArchiveRejected(f"member {member.name!r} cannot be read")
                size, digest = _copy_member(
                    source,
                    parent / parts[-1],
                    declared=member.size,
                    budget=limits.max_bytes - total,
                    forbidden=forbidden,
                )
                total += size
                files.append(
                    ExtractedFile(path=PurePosixPath(*parts).as_posix(), size=size, sha256=digest)
                )
    except tarfile.TarError as error:
        raise ArchiveRejected(f"the archive is unreadable: {type(error).__name__}") from error
    except FileExistsError as error:
        raise ArchiveRejected("a destination already exists") from error
    return tuple(files)


def read_single_file(
    archive: IO[bytes],
    name: str,
    max_bytes: int,
    *,
    forbidden: tuple[bytes, ...] = (),
) -> bytes:
    """The bytes of the one regular file `name` that the tar `archive` holds.

    Raise `ArchiveRejected` unless the archive holds exactly that one regular
    member, at most `max_bytes` long, containing none of `forbidden`.
    """

    content: bytes | None = None
    try:
        with tarfile.open(fileobj=archive, mode="r|") as stream:
            for member in stream:
                if content is not None:
                    raise ArchiveRejected("the archive holds more than one member")
                if member.name != name or not member.isreg():
                    raise ArchiveRejected(f"the archive member is not the regular file {name!r}")
                if member.size > max_bytes:
                    raise ArchiveRejected(f"{name!r} is larger than {max_bytes} bytes")
                source = stream.extractfile(member)
                if source is None:
                    raise ArchiveRejected(f"{name!r} cannot be read")
                content = source.read(max_bytes + 1)
                if len(content) != member.size:
                    raise ArchiveRejected(f"{name!r} is truncated in the archive")
    except tarfile.TarError as error:
        raise ArchiveRejected(f"the archive is unreadable: {type(error).__name__}") from error
    if content is None:
        raise ArchiveRejected(f"the archive does not hold {name!r}")
    if _contains(content, forbidden):
        raise ArchiveRejected(f"{name!r} contains a credential")
    return content
