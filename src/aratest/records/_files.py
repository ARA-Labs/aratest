"""Write, read, and merge check records as JSON files."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Final, get_args

from pydantic import ValidationError

from aratest.claims import CheckRecord, CheckRecordFormatVersion
from aratest.records._errors import RecordFormatError, RecordVersionError

SUPPORTED_FORMAT_VERSIONS: Final[tuple[int, ...]] = get_args(CheckRecordFormatVersion)
"""The `CheckRecord.format_version` values this package reads."""


def save_record(record: CheckRecord, path: Path) -> None:
    """Write `record` to `path` as indented UTF-8 JSON, replacing any file there.

    The JSON is written to a temporary file in `path.parent`, flushed and
    synced, then moved onto `path`, so a reader never sees a partial record.
    The parent directory is not synced, so the move itself may not survive
    a sudden power loss. Directories are not created: a missing parent
    raises `FileNotFoundError`. On any failure the temporary file is removed
    and the error re-raised.
    """

    text = record.model_dump_json(indent=2)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        if temporary is not None:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()
        raise


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"the key {key!r} appears twice in one object")
        obj[key] = value
    return obj


def _no_constant(constant: str) -> object:
    raise ValueError(f"{constant} is not a JSON number")


def load_record(path: Path) -> CheckRecord:
    """Read the `CheckRecord` saved at `path`.

    The file must be UTF-8 strict JSON: a repeated object key or a NaN or
    infinity constant is refused. Its root must be an object whose
    `format_version` is an integer (not a boolean) that this package reads.
    The record is then validated through its JSON validation path, so it
    decodes exactly as `check` built it.

    Raise `FileNotFoundError` when there is no file, `RecordVersionError`
    for an unsupported integer version (before the rest is validated), and
    `RecordFormatError` for anything else that is not a valid record.
    """

    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as err:
        raise RecordFormatError(path, f"the file is not UTF-8 text: {err}") from err
    try:
        root = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_no_constant)
    except ValueError as err:
        raise RecordFormatError(path, f"the file is not strict JSON: {err}") from err
    if not isinstance(root, dict):
        raise RecordFormatError(path, f"the JSON root is {type(root).__name__}, not an object")
    if "format_version" not in root:
        raise RecordFormatError(path, "the record has no format_version")
    version = root["format_version"]
    if type(version) is not int:
        raise RecordFormatError(
            path, f"format_version is {version!r}, not an integer format version"
        )
    if version not in SUPPORTED_FORMAT_VERSIONS:
        raise RecordVersionError((version,), SUPPORTED_FORMAT_VERSIONS, path=path)
    try:
        return CheckRecord.model_validate_json(text)
    except ValidationError as err:
        raise RecordFormatError(path, str(err)) from err


def merge_records(first: CheckRecord, /, *rest: CheckRecord) -> CheckRecord:
    """One record holding the checks of every argument, in argument order.

    This is how the several properties of one claim share one record file.
    Raise `RecordVersionError` when the records' format versions differ.
    """

    records = (first, *rest)
    versions = tuple(record.format_version for record in records)
    if len(set(versions)) > 1:
        raise RecordVersionError(versions, SUPPORTED_FORMAT_VERSIONS)
    return CheckRecord(
        format_version=first.format_version,
        checks=tuple(check for record in records for check in record.checks),
    )
