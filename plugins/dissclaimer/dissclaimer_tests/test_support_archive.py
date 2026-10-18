"""Contained extraction of the model's support files from an untrusted tar archive.

Each test builds its archive inline with `tarfile`, extracts it with the
production reader into a fresh directory inside its own
`TemporaryDirectory`, and checks what landed on disk and what did not.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar, Final

import pytest
from dissclaimer.agents.openhands import (
    ArchiveLimits,
    ArchiveRejected,
    SessionStop,
    SupportVerified,
    extract_archive,
    finalize,
    read_single_file,
    report_validator,
)
from pydantic import BaseModel

from aratest.claims import SchemaRef
from aratest.experiments import read_report, report_schema, write_report_atomically

_LIMITS: Final = ArchiveLimits(max_files=4, max_bytes=64)
_OUTSIDE: Final = b"host file that must not change\n"

type Member = tuple[str, bytes | None, bytes]
"""A member's name, its tar type flag (`None` for a regular file), and its content
or link target."""


def _archive(*members: Member) -> io.BytesIO:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name, kind, payload in members:
            info = tarfile.TarInfo(name)
            if kind is None:
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
                continue
            info.type = kind
            if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                info.linkname = payload.decode()
            archive.addfile(info)
    buffer.seek(0)
    return buffer


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every path under `root`, with file bytes, or `None` for a directory."""

    found: dict[str, bytes | None] = {}
    for directory, directories, files in os.walk(root):
        for name in directories:
            found[os.path.relpath(os.path.join(directory, name), root)] = None
        for name in files:
            path = Path(directory, name)
            found[os.path.relpath(path, root)] = path.read_bytes()
    return found


@pytest.mark.parametrize(
    "members",
    [
        [("/etc/passwd", None, b"x")],
        [("../escape.txt", None, b"x")],
        [("support/../../escape.txt", None, b"x")],
        [("support/./runner.py", None, b"x")],
        [("support//runner.py", None, b"x")],
        [("support\\..\\escape.txt", None, b"x")],
        [("C:/escape.txt", None, b"x")],
        [("elsewhere/runner.py", None, b"x")],
        [("support/link", tarfile.SYMTYPE, b"/etc/passwd")],
        [("support/a.txt", None, b"x"), ("support/hard", tarfile.LNKTYPE, b"support/a.txt")],
        [("support/device", tarfile.CHRTYPE, b"")],
        [("support/fifo", tarfile.FIFOTYPE, b"")],
        [("support/a.txt", None, b"x"), ("support/a.txt", None, b"y")],
        [("support/a", None, b"x"), ("support/a/b.txt", None, b"y")],
        [("support/a/b.txt", None, b"x"), ("support/a", None, b"y")],
        [("support", None, b"x")],
        [(f"support/{index}.txt", None, b"x") for index in range(5)],
        [("support/big.bin", None, bytes(65))],
        [("support/a.bin", None, bytes(40)), ("support/b.bin", None, bytes(40))],
        [("support/log.txt", None, b"key=sk-isolated-test-credential\n")],
        [("support/log.json", None, b'{"key":"\\u0073k-isolated-test-credential"}')],
        [("support/sk-isolated-test-credential.txt", None, b"safe bytes")],
    ],
    ids=[
        "absolute",
        "parent",
        "nested-parent",
        "dot-segment",
        "empty-segment",
        "backslash",
        "drive",
        "outside-root",
        "symlink",
        "hardlink",
        "device",
        "fifo",
        "duplicate",
        "beneath-a-file",
        "file-over-a-directory",
        "root-as-file",
        "too-many-files",
        "one-file-too-large",
        "too-many-bytes",
        "credential",
        "escaped-credential",
        "credential-in-name",
    ],
)
def test_an_unsafe_archive_is_refused_and_nothing_outside_changes(
    members: list[Member],
) -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "outside.txt").write_bytes(_OUTSIDE)
        destination = root / "staging"
        destination.mkdir()

        with pytest.raises(ArchiveRejected):
            extract_archive(
                _archive(*members),
                destination,
                _LIMITS,
                strip_root="support",
                forbidden=(b"sk-isolated-test-credential",),
            )

        assert sorted(os.listdir(root)) == ["outside.txt", "staging"]
        assert (root / "outside.txt").read_bytes() == _OUTSIDE
        assert all(
            not stat.S_ISLNK(os.lstat(destination / path).st_mode) for path in _tree(destination)
        )


def test_a_safe_archive_is_extracted_as_private_regular_files_with_host_digests() -> None:
    runner = b"import json\nprint(json.dumps({'value': 1.0}))\n"
    log = b"seed 0 done\n"
    with TemporaryDirectory() as temporary:
        destination = Path(temporary, "staging")
        destination.mkdir()

        extracted = extract_archive(
            _archive(
                ("support/", tarfile.DIRTYPE, b""),
                ("support/runner.py", None, runner),
                ("support/logs/run.txt", None, log),
            ),
            destination,
            _LIMITS,
            strip_root="support",
        )

        assert [(item.path, item.size, item.sha256) for item in extracted] == [
            ("runner.py", len(runner), hashlib.sha256(runner).hexdigest()),
            ("logs/run.txt", len(log), hashlib.sha256(log).hexdigest()),
        ]
        assert _tree(destination) == {"runner.py": runner, "logs": None, "logs/run.txt": log}
        for path in ("runner.py", "logs/run.txt"):
            mode = os.lstat(destination / path).st_mode
            assert stat.S_ISREG(mode) and stat.S_IMODE(mode) & 0o177 == 0


class Score(BaseModel, frozen=True, extra="forbid"):
    case_schema: ClassVar[SchemaRef] = SchemaRef(id="dissclaimer-tests.score", version="1")

    value: float


def test_a_model_written_runner_is_support_data_whose_digest_survives_the_report() -> None:
    runner = b"print('runner written by the model')\n"
    draft = json.dumps(
        {
            "format_version": "1",
            "status": "complete",
            "batch": {
                "schema_ref": {"id": "dissclaimer-tests.score", "version": "1"},
                "cases": [{"case_id": "seed-0", "value": {"value": 0.5}}],
                "coverage": {"expected": 1, "obtained": 1, "complete": True},
            },
            "supporting_files": [{"path": "runner.py", "description": "the runner"}],
        }
    ).encode()
    with TemporaryDirectory() as temporary:
        run_directory = Path(temporary).resolve()
        os.chmod(run_directory, 0o700)
        staging = run_directory / "staging"
        staging.mkdir()
        files = extract_archive(
            _archive(("support/runner.py", None, runner)), staging, _LIMITS, strip_root="support"
        )
        report = finalize(
            draft,
            SessionStop(kind="finished", accounting="measured", detail="finished"),
            report_validator(report_schema(Score)),
            SupportVerified(directory_name="report.json.support", files=files),
        )

        published = read_report(write_report_atomically(report, run_directory / "report.json"))

        [ref] = published.supporting_files
        assert ref.path == "report.json.support/runner.py"
        assert ref.sha256 == hashlib.sha256(runner).hexdigest()


@pytest.mark.parametrize(
    "members",
    [
        [],
        [("report.json", None, b"{}"), ("extra.json", None, b"{}")],
        [("other.json", None, b"{}")],
        [("report.json", tarfile.SYMTYPE, b"/etc/passwd")],
        [("report.json", None, bytes(65))],
    ],
    ids=["empty", "two-members", "wrong-name", "symlink", "too-large"],
)
def test_a_draft_archive_must_hold_exactly_one_small_regular_report(
    members: list[Member],
) -> None:
    with pytest.raises(ArchiveRejected):
        read_single_file(_archive(*members), "report.json", 64)


def test_a_draft_archive_yields_the_reports_exact_bytes() -> None:
    content = b'{"format_version": "1"}'

    assert read_single_file(_archive(("report.json", None, content)), "report.json", 64) == content


@pytest.mark.parametrize(
    "members",
    [
        [("support/openhands-events.jsonl", None, b"{}\n")],
        [("support/openhands-events.jsonl/", tarfile.DIRTYPE, b"")],
        [("support/openhands-events.jsonl/inner.txt", None, b"x")],
        [("support/runner.py", None, b"x"), ("support/openhands-events.jsonl", None, b"{}\n")],
        [("support/OpenHands-Events.JSONL", None, b"{}\n")],
    ],
    ids=[
        "file",
        "directory",
        "descendant-without-directory-entry",
        "after-a-safe-member",
        "other-letter-case",
    ],
)
def test_a_reserved_first_segment_refuses_the_whole_support_set(members: list[Member]) -> None:
    with TemporaryDirectory() as temporary:
        destination = Path(temporary, "staging")
        destination.mkdir()

        with pytest.raises(ArchiveRejected):
            extract_archive(
                _archive(*members),
                destination,
                _LIMITS,
                strip_root="support",
                reserved=frozenset({"openhands-events.jsonl"}),
            )


def test_a_reserved_name_deeper_in_the_tree_is_an_ordinary_file() -> None:
    with TemporaryDirectory() as temporary:
        destination = Path(temporary, "staging")
        destination.mkdir()

        extracted = extract_archive(
            _archive(("support/logs/openhands-events.jsonl", None, b"{}\n")),
            destination,
            _LIMITS,
            strip_root="support",
            reserved=frozenset({"openhands-events.jsonl"}),
        )

        assert [item.path for item in extracted] == ["logs/openhands-events.jsonl"]
