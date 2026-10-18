"""`aratest replay`: recheck saved `CheckRecord` files with the installed relations.

Replay reads only the record files and the installed relations. It never
opens an ARA, builds a generator, or loads an experiment report. A record
whose relation kind is missing, at another version, or of another case
schema is reported as an error and nothing of it runs; a changed source
digest under the same version only warns, and both outcomes are shown.
"""

from __future__ import annotations

import warnings
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Annotated

import typer

from aratest.claims import (
    EntryPointError,
    RelationDigestError,
    RelationRegistry,
    claim_standing,
)
from aratest.cli import _exit
from aratest.cli._output import (
    OutputFormat,
    ReplayOutput,
    ReplayPropertyOutput,
    ReplayRecordOutput,
    emit,
    error,
    warn,
)
from aratest.records import (
    RecordFormatError,
    RecordVersionError,
    RelationDriftWarning,
    ReplayCompatibilityError,
    ReplayReport,
    load_record,
    replay,
)


def _record_files(paths: Sequence[Path]) -> Iterator[Path | ReplayRecordOutput]:
    """Each record file `paths` name, in order, or the error that refuses an input.

    A directory contributes its regular `*.json` files in sorted order. A
    child that is a symlink must resolve inside the directory.
    """

    for path in paths:
        if path.is_dir():
            root = path.resolve()
            try:
                children = sorted(path.iterdir(), key=lambda child: child.name)
            except OSError as err:
                yield ReplayRecordOutput(
                    path=str(path), error=f"cannot list the directory: {err.strerror or err}"
                )
                continue
            for child in children:
                if not child.name.endswith(".json"):
                    continue
                if child.is_symlink() and not child.resolve().is_relative_to(root):
                    yield ReplayRecordOutput(
                        path=str(child), error="a symlink that resolves outside its directory"
                    )
                    continue
                if child.is_file():
                    yield child
        elif path.is_file():
            yield path
        elif path.exists() or path.is_symlink():
            yield ReplayRecordOutput(path=str(path), error="not a regular file or directory")
        else:
            yield ReplayRecordOutput(path=str(path), error="no such file or directory")


def _replay_file(path: Path, registry: RelationRegistry) -> ReplayRecordOutput:
    """Load and replay the record at `path`; an unreplayable record is an error entry."""

    try:
        record = load_record(path)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            report: ReplayReport = replay(record, relations=registry)
    except (
        OSError,
        RecordFormatError,
        RecordVersionError,
        ReplayCompatibilityError,
        EntryPointError,
        RelationDigestError,
    ) as err:
        if isinstance(err, OSError):
            return ReplayRecordOutput(path=str(path), error=f"cannot read: {err.strerror or err}")
        return ReplayRecordOutput(path=str(path), error=str(err))
    for item in caught:
        drift = item.message
        if isinstance(drift, RelationDriftWarning):
            warn(
                f"{path}: relation {drift.kind!r} version {drift.version!r} changed source: "
                f"recorded digest {drift.recorded_digest or 'none'}, "
                f"installed digest {drift.current_digest}"
            )
        else:
            warn(f"{path}: {drift}")
    return ReplayRecordOutput(
        path=str(path),
        checks=tuple(
            ReplayPropertyOutput(
                claim_id=entry.claim_id,
                kind=entry.recorded_relation.kind,
                version=entry.recorded_relation.version,
                recorded_outcome=entry.recorded_outcome,
                recomputed_outcome=entry.recomputed.outcome,
                recorded_refinement=entry.recorded_refinement,
                recomputed_refinement=entry.recomputed.refinement,
                recorded_statistic=entry.recorded_statistic,
                recomputed_statistic=entry.recomputed.statistic,
                digest_drift=entry.drift,
                matches=entry.matches,
            )
            for entry in report.entries
        ),
    )


def run_replay(paths: Sequence[Path]) -> ReplayOutput:
    """Replay every record `paths` name; the exit code follows the recomputed outcomes.

    Any input or record error makes it 3. Otherwise it is 1 when a
    recomputed check is violated, 4 when none is but some is undecided, 0
    when every check holds, and 5 when there is no check at all.
    """

    registry = RelationRegistry.default()
    records = tuple(
        item if isinstance(item, ReplayRecordOutput) else _replay_file(item, registry)
        for item in _record_files(paths)
    )
    for record in records:
        if record.error is not None:
            error(f"{record.path}: {record.error}")
    standings = [
        claim_standing([check.recomputed_outcome]) for record in records for check in record.checks
    ]
    failed = any(record.error is not None for record in records)
    return ReplayOutput(
        records=records, exit_code=_exit.ERROR if failed else _exit.run_exit_code(standings)
    )


def replay_command(
    paths: Annotated[
        list[Path],
        typer.Argument(help="Record files, or directories of *.json record files."),
    ],
    output_format: Annotated[
        OutputFormat, typer.Option("--format", help="Print text, or one JSON document.")
    ] = "text",
) -> None:
    """Recheck saved check records with the installed relations.

    Exit 0 when every recomputed check holds, 1 when one is violated, 3 when
    an input or record cannot be read or replayed, 4 when nothing is
    violated but some check is undecided, and 5 when there is no check.
    """

    try:
        output = run_replay(paths)
    except Exception as err:
        error(f"internal error: {type(err).__qualname__}: {err}")
        raise typer.Exit(_exit.ERROR) from err
    emit(output, output_format)
    raise typer.Exit(output.exit_code)
