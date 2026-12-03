"""What `aratest test` and `aratest replay` print: JSON output models and text renderers.

`--format json` prints one model as JSON on stdout. The JSON keeps every
structured field (outcome, witnesses, refinement, statistic) as data; nothing
is recovered by parsing a note. Text output is for people and carries no
compatibility promise. Warnings and errors go to stderr in both formats.
"""

from __future__ import annotations

from typing import Literal

import typer
from pydantic import BaseModel, FiniteFloat, computed_field

from aratest.ara import EvidenceProblem
from aratest.claims import (
    ClaimResult,
    ClaimStanding,
    Holds,
    Inconclusive,
    NoVerdict,
    Outcome,
    Refinement,
    Violated,
)

OutputFormat = Literal["text", "json"]
"""How a command prints its result."""


def _witness_ids(outcome: Outcome) -> tuple[str, ...]:
    if isinstance(outcome, Violated):
        return tuple(witness.case_id for witness in outcome.witnesses)
    return ()


class PropertyOutput(BaseModel, frozen=True, extra="forbid"):
    """One declared property of a claim and its outcome.

    `version` is the deciding relation's version, or `None` when no relation
    decided the property (it was pending, unclassified, or not
    applicable to the evidence). `checked` is true when `check` ran, so the
    property's record can be saved.
    """

    kind: str
    version: str | None
    outcome: Outcome
    note: str = ""
    refinement: Refinement | None = None
    statistic: FiniteFloat | None = None
    checked: bool

    @computed_field  # type: ignore[prop-decorator]
    @property
    def witnesses(self) -> tuple[str, ...]:
        """The witness case IDs of a violation; empty otherwise."""

        return _witness_ids(self.outcome)

    @classmethod
    def of_result(cls, result: ClaimResult) -> PropertyOutput:
        """The output of a property `check` decided."""

        return cls(
            kind=result.relation.kind,
            version=result.relation.version,
            outcome=result.outcome,
            note=result.note,
            refinement=result.refinement,
            statistic=result.statistic,
            checked=True,
        )

    @classmethod
    def unchecked(cls, kind: str, version: str | None, outcome: NoVerdict) -> PropertyOutput:
        """The output of a property that never reached `check`."""

        return cls(kind=kind, version=version, outcome=outcome, checked=False)


class ClaimOutput(BaseModel, frozen=True, extra="forbid"):
    """One selected claim: its standing, its properties, and its saved record, if any.

    `problems` says why the claim's declaration is invalid. When it is not
    empty, none of the claim's properties is checked, its standing is
    `undecided`, and the run's `exit_code` is 2. `properties` is empty when
    the declaration could not be read into properties.
    """

    claim_id: str
    standing: ClaimStanding
    properties: tuple[PropertyOutput, ...]
    record: str | None = None
    problems: tuple[str, ...] = ()


class TestOutput(BaseModel, frozen=True, extra="forbid"):
    """The result of one `aratest test` run.

    `undeclared` lists the selected claims that declare no property; they
    take no part in the exit code. `evidence_problems` lists the problems of
    the evidence map, which make `exit_code` 2. `record_errors` lists the
    records that could not be written, which makes `exit_code` 3.
    """

    format_version: Literal["1"] = "1"
    ara: str
    results: str | None = None
    claims: tuple[ClaimOutput, ...]
    undeclared: tuple[str, ...]
    evidence_problems: tuple[EvidenceProblem, ...] = ()
    record_errors: tuple[str, ...] = ()
    exit_code: int


class ReplayPropertyOutput(BaseModel, frozen=True, extra="forbid"):
    """One replayed property check: the recorded result next to the recomputed one.

    `witnesses` are the recomputed witness case IDs. `digest_drift` is true
    when the installed relation's source digest is not the recorded one.
    """

    claim_id: str
    kind: str
    version: str
    recorded_outcome: Outcome
    recomputed_outcome: Outcome
    recorded_refinement: Refinement | None = None
    recomputed_refinement: Refinement | None = None
    recorded_statistic: FiniteFloat | None = None
    recomputed_statistic: FiniteFloat | None = None
    digest_drift: bool
    matches: bool

    @computed_field  # type: ignore[prop-decorator]
    @property
    def witnesses(self) -> tuple[str, ...]:
        """The recomputed witness case IDs of a violation; empty otherwise."""

        return _witness_ids(self.recomputed_outcome)


class ReplayRecordOutput(BaseModel, frozen=True, extra="forbid"):
    """One record file: its replayed checks, or why it could not be replayed."""

    path: str
    checks: tuple[ReplayPropertyOutput, ...] = ()
    error: str | None = None


class ReplayOutput(BaseModel, frozen=True, extra="forbid"):
    """The result of one `aratest replay` run."""

    format_version: Literal["1"] = "1"
    records: tuple[ReplayRecordOutput, ...]
    exit_code: int


def _outcome_text(outcome: Outcome) -> str:
    match outcome:
        case Holds():
            return "holds"
        case Violated():
            return f"violated (witnesses: {', '.join(_witness_ids(outcome))})"
        case Inconclusive():
            return "inconclusive"
        case NoVerdict():
            detail = f": {outcome.detail}" if outcome.detail else ""
            return f"no verdict ({outcome.reason}){detail}"


def _details(note: str, refinement: Refinement | None, statistic: float | None) -> tuple[str, ...]:
    lines: list[str] = []
    if refinement is not None:
        lines.append(f"refinement: {refinement.label}")
    if statistic is not None:
        lines.append(f"statistic: {statistic}")
    if note:
        lines.append(f"note: {note}")
    return tuple(lines)


def render_test(output: TestOutput) -> str:
    """`output` as text for a person to read."""

    lines = [f"ARA: {output.ara}"]
    if output.results is not None:
        lines.append(f"results: {output.results}")
    for claim in output.claims:
        lines.append("")
        lines.append(f"{claim.claim_id}: {claim.standing}")
        if not claim.properties:
            lines.extend(f"  invalid declaration: {problem}" for problem in claim.problems)
        for prop in claim.properties:
            version = f"@{prop.version}" if prop.version is not None else ""
            lines.append(f"  {prop.kind}{version}: {_outcome_text(prop.outcome)}")
            lines.extend(
                f"    {line}" for line in _details(prop.note, prop.refinement, prop.statistic)
            )
        if claim.record is not None:
            lines.append(f"  record: {claim.record}")
    if output.undeclared:
        lines.append("")
        lines.append(f"undeclared claims: {', '.join(output.undeclared)}")
    if output.evidence_problems:
        lines.append("")
        lines.append("evidence map problems:")
        lines.extend(
            f"  {problem.path}: {problem.reason}: {problem.detail}"
            for problem in output.evidence_problems
        )
    lines.append("")
    standings = [claim.standing for claim in output.claims]
    lines.append(
        f"{standings.count('holds')} hold, {standings.count('violated')} violated, "
        f"{standings.count('undecided')} undecided; exit code {output.exit_code}"
    )
    return "\n".join(lines)


def render_replay(output: ReplayOutput) -> str:
    """`output` as text for a person to read."""

    lines: list[str] = []
    for record in output.records:
        lines.append(f"{record.path}:")
        if record.error is not None:
            lines.append(f"  error: {record.error}")
        for item in record.checks:
            marks = "matches" if item.matches else "DIFFERS from the record"
            drift = ", source digest drift" if item.digest_drift else ""
            lines.append(f"  {item.claim_id} {item.kind}@{item.version}: {marks}{drift}")
            lines.append(f"    recorded:   {_outcome_text(item.recorded_outcome)}")
            lines.extend(
                f"      {line}"
                for line in _details("", item.recorded_refinement, item.recorded_statistic)
            )
            lines.append(f"    recomputed: {_outcome_text(item.recomputed_outcome)}")
            lines.extend(
                f"      {line}"
                for line in _details("", item.recomputed_refinement, item.recomputed_statistic)
            )
    lines.append(f"exit code {output.exit_code}")
    return "\n".join(lines)


def emit(output: TestOutput | ReplayOutput, output_format: OutputFormat) -> None:
    """Print `output` once on stdout in `output_format`."""

    if output_format == "json":
        typer.echo(output.model_dump_json(indent=2))
    elif isinstance(output, TestOutput):
        typer.echo(render_test(output))
    else:
        typer.echo(render_replay(output))


def warn(message: str) -> None:
    """Print a warning on stderr."""

    typer.echo(f"warning: {message}", err=True)


def error(message: str) -> None:
    """Print an error on stderr."""

    typer.echo(f"error: {message}", err=True)
