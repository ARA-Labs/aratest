"""Publishing experiment reports at the agent boundary.

Every test publishes into, or refuses, a real path inside its own
`TemporaryDirectory`, and reads results back through the production
reader. Report parsing and the status table are covered by
`test_report_reader.py`.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aratest.catalog.cases import Run, RunBatch
from aratest.claims import CaseBatch, Coverage
from aratest.experiments import (
    ExperimentReport,
    GenerationReason,
    GenerationStopped,
    OutputPathOccupied,
    OutputPathRejected,
    load_cases,
    read_report,
    write_report_atomically,
)
from aratest.generators import case_batches

_VALUES = st.sampled_from([0.0, 0.25, -7.5, 1e300])


@st.composite
def _runs(draw: st.DrawFn, arm: str) -> tuple[Run, ...]:
    """One to three runs of `arm`, each with a value and samples or with a failure."""

    runs: list[Run] = []
    for repetition in range(draw(st.integers(min_value=1, max_value=3))):
        run_id = f"{arm}-{repetition}"
        if draw(st.booleans()):
            runs.append(Run(run_id=run_id, repetition=repetition, error="CUDA out of memory"))
            continue
        samples = tuple(draw(st.lists(_VALUES, max_size=2)))
        runs.append(
            Run(
                run_id=run_id,
                repetition=repetition,
                value=draw(_VALUES),
                samples=samples,
                sample_ids=tuple(f"row-{index}" for index in range(len(samples))),
            )
        )
    return tuple(runs)


@st.composite
def _run_batches(draw: st.DrawFn) -> RunBatch:
    return RunBatch(
        metric="accuracy", reference=draw(_runs("reference")), treatment=draw(_runs("treatment"))
    )


def _short_of(batch: CaseBatch[RunBatch], missing: int) -> CaseBatch[RunBatch]:
    """`batch` with `missing` more cases expected than it holds."""

    coverage = Coverage(
        expected=len(batch.cases) + missing,
        obtained=len(batch.cases),
        complete=False,
        reasons=(f"{missing} seeds did not finish",),
    )
    return CaseBatch[RunBatch](schema_ref=batch.schema_ref, cases=batch.cases, coverage=coverage)


def _listing(directory: Path) -> list[str]:
    return sorted(os.listdir(directory))


@given(
    batch=case_batches(_run_batches(), case_model=RunBatch, min_size=1, max_size=3),
    missing=st.integers(min_value=0, max_value=2),
)
def test_a_published_report_loads_as_exactly_the_batch_it_holds(
    batch: CaseBatch[RunBatch], missing: int
) -> None:
    if missing == 0:
        report = ExperimentReport(format_version="1", status="complete", batch=batch.saved())
        expected = batch
    else:
        expected = _short_of(batch, missing)
        reason = GenerationReason(code="budget_exhausted", detail="the budget ran out")
        report = ExperimentReport(
            format_version="1", status="incomplete", reason=reason, batch=expected.saved()
        )

    with TemporaryDirectory() as directory:
        path = Path(directory) / "report.json"
        published = write_report_atomically(report, path)
        assert published == path
        assert _listing(Path(directory)) == ["report.json"]
        assert read_report(path) == report
        loaded = load_cases(path, RunBatch)

    assert [case.case_id for case in loaded.cases] == [case.case_id for case in batch.cases]
    assert [case.value for case in loaded.cases] == [case.value for case in batch.cases]
    assert loaded.coverage.expected == expected.coverage.expected
    assert loaded.coverage.obtained == expected.coverage.obtained
    assert loaded.coverage.complete is (missing == 0)
    if missing > 0:
        assert "budget_exhausted" in loaded.coverage.reasons


@given(batch=case_batches(_run_batches(), case_model=RunBatch, min_size=0, max_size=2))
def test_a_published_failure_keeps_its_reason_and_partial_runs(
    batch: CaseBatch[RunBatch],
) -> None:
    partial = _short_of(batch, 1).saved()
    reason = GenerationReason(code="environment_unbuildable", detail="CUDA 12 is not available")
    report = ExperimentReport(format_version="1", status="failed", reason=reason, batch=partial)

    with TemporaryDirectory() as directory:
        path = write_report_atomically(report, Path(directory) / "report.json")
        assert read_report(path) == report
        with pytest.raises(GenerationStopped) as stopped:
            load_cases(path, RunBatch)

    assert stopped.value.outcome.reason == reason
    assert stopped.value.outcome.partial == partial


_Occupant = Literal["file", "directory", "dangling symlink", "symlink to a file"]


def _occupy(directory: Path, path: Path, occupant: _Occupant) -> None:
    match occupant:
        case "file":
            path.write_text("earlier evidence", encoding="utf-8")
        case "directory":
            path.mkdir()
        case "dangling symlink":
            path.symlink_to(directory / "elsewhere.json")
        case "symlink to a file":
            (directory / "elsewhere.json").write_text("earlier evidence", encoding="utf-8")
            path.symlink_to(directory / "elsewhere.json")


@pytest.mark.parametrize("occupant", ["file", "directory", "dangling symlink", "symlink to a file"])
def test_publication_refuses_an_occupied_destination_and_leaves_it_untouched(
    occupant: _Occupant,
) -> None:
    report = ExperimentReport(
        format_version="1",
        status="declined",
        reason=GenerationReason(code="exceeds_compute", detail="needs 64 GPUs"),
    )

    with TemporaryDirectory() as directory:
        root = Path(directory)
        path = root / "report.json"
        _occupy(root, path, occupant)
        before = _listing(root)

        with pytest.raises(OutputPathOccupied):
            write_report_atomically(report, path)

        assert _listing(root) == before
        match occupant:
            case "file":
                assert path.read_text(encoding="utf-8") == "earlier evidence"
            case "directory":
                assert path.is_dir() and _listing(path) == []
            case "dangling symlink":
                assert path.is_symlink() and not path.exists()
            case "symlink to a file":
                assert path.is_symlink()
                assert (root / "elsewhere.json").read_text(encoding="utf-8") == "earlier evidence"


_Unsafe = Literal[
    "relative path",
    "parent segment",
    "missing directory",
    "symlinked directory",
    "group-writable directory",
    "world-writable directory",
]


def _unsafe_path(root: Path, unsafe: _Unsafe) -> Path:
    attempt = root / "attempt"
    attempt.mkdir(mode=0o700)
    match unsafe:
        case "relative path":
            return Path("attempt/report.json")
        case "parent segment":
            return attempt / ".." / "attempt" / "report.json"
        case "missing directory":
            return root / "missing" / "report.json"
        case "symlinked directory":
            (root / "link").symlink_to(attempt, target_is_directory=True)
            return root / "link" / "report.json"
        case "group-writable directory":
            attempt.chmod(0o770)
            return attempt / "report.json"
        case "world-writable directory":
            attempt.chmod(0o707)
            return attempt / "report.json"


@pytest.mark.parametrize(
    "unsafe",
    [
        "relative path",
        "parent segment",
        "missing directory",
        "symlinked directory",
        "group-writable directory",
        "world-writable directory",
    ],
)
def test_publication_refuses_a_directory_that_the_attempt_does_not_own(unsafe: _Unsafe) -> None:
    report = ExperimentReport(
        format_version="1",
        status="declined",
        reason=GenerationReason(code="not_admitted", detail="the ARA has no runnable code"),
    )

    with TemporaryDirectory() as directory:
        root = Path(directory)
        path = _unsafe_path(root, unsafe)

        with pytest.raises(OutputPathRejected) as refused:
            write_report_atomically(report, path)

        assert not isinstance(refused.value, OutputPathOccupied)
        assert _listing(root / "attempt") == []


def test_a_filesystem_failure_during_publication_propagates_and_leaves_nothing_behind() -> None:
    report = ExperimentReport(
        format_version="1",
        status="declined",
        reason=GenerationReason(code="not_admitted", detail="the ARA has no runnable code"),
    )

    with TemporaryDirectory() as directory:
        root = Path(directory)
        # The name itself fits, but the temporary file's longer name does not.
        path = root / f"{'r' * 245}.json"

        with pytest.raises(OSError) as failed:
            write_report_atomically(report, path)

        assert failed.value.errno == errno.ENAMETOOLONG
        assert _listing(root) == []
