"""`aratest test`: check an ARA's declared properties and combine them per claim.

Without `--results`, every property is checked on the numbers the ARA
reports: `bind`, then `ReportedEvidence(...).generate()`, then `check`. With
`--results REPORT.json` and one `--claim`, the claim's properties are checked
on the cases of an existing experiment report instead.

A property that cannot be checked (a pending or unclassified kind,
missing evidence, cases the evidence cannot supply, or a stopped generation)
is shown as `NoVerdict` and leaves its claim undecided; it never lets a claim
hold. A claim with an invalid declaration is undecided as a whole, and an
invalid evidence map entry leaves the properties that may need it undecided;
the other claims are still checked, and the exit code is 2. Each violated
claim's executed checks are saved as one `CheckRecord`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer

from aratest.ara import AraArtifact, SpecError
from aratest.claims import (
    BindingError,
    ClaimResult,
    Declaration,
    DeclarationError,
    EntryPointError,
    MissingEvidence,
    NoVerdict,
    Pending,
    Relation,
    RelationContractError,
    RelationDigestError,
    RelationRegistry,
    Unclassified,
    UnknownClaim,
    Violated,
    bind,
    check,
    claim_standing,
    is_reported_relation,
    schema_ref_of,
)
from aratest.cli import _exit
from aratest.cli._output import (
    ClaimOutput,
    OutputFormat,
    PropertyOutput,
    TestOutput,
    emit,
    error,
)
from aratest.cli._records import DEFAULT_RECORDS_DIR, RecordWriteError, save_claim_record
from aratest.experiments import (
    ExperimentReport,
    GenerationStopped,
    ResultFileError,
    load_cases,
    read_report,
)
from aratest.generators import NotReportedKind, ReportedEvidence


class Abort(Exception):
    """The command stops before printing a result, with exit code `code`."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class _Checked:
    """One declared property: what is shown, and the result when `check` ran."""

    output: PropertyOutput
    result: ClaimResult | None = None


def _routed(
    declaration: Declaration, registry: RelationRegistry
) -> Relation[Any, Any, Any] | _Checked:
    """The relation `declaration`'s kind routes to, or the undecided property when none does."""

    route = registry.route(declaration.kind)
    if isinstance(route, Pending):
        return _Checked(
            PropertyOutput.unchecked(
                declaration.kind,
                None,
                NoVerdict(
                    reason="pending", detail=f"no relation implements kind {route.kind!r} yet"
                ),
            )
        )
    if isinstance(route, Unclassified):
        return _Checked(
            PropertyOutput.unchecked(
                declaration.kind,
                None,
                NoVerdict(
                    reason="unclassified",
                    detail=f"no relation is installed for kind {route.kind!r}",
                ),
            )
        )
    return route


def _not_checked(relation: Relation[Any, Any, Any], detail: str) -> _Checked:
    return _Checked(
        PropertyOutput.unchecked(
            relation.kind, relation.version, NoVerdict(reason="missing_evidence", detail=detail)
        )
    )


def _check_reported(
    declaration: Declaration, artifact: AraArtifact, registry: RelationRegistry
) -> _Checked:
    """Check `declaration` on the numbers `artifact` reports."""

    relation = _routed(declaration, registry)
    if isinstance(relation, _Checked):
        return relation
    if not is_reported_relation(relation):
        schema = schema_ref_of(relation.case_model)
        return _not_checked(
            relation,
            f"not checked on reported evidence: kind {relation.kind!r} needs "
            f"{schema.id}@{schema.version} cases from an experiment",
        )
    view = artifact.for_property(declaration)
    try:
        bound = bind(declaration, view, case_model=relation.case_model, relations=registry)
    except BindingError as err:
        return _Checked(PropertyOutput.unchecked(relation.kind, relation.version, err.no_verdict))
    try:
        batch = ReportedEvidence(declaration, view, relations=registry).generate()
    except NotReportedKind as err:
        return _not_checked(relation, f"not checked on reported evidence: {err}")
    except MissingEvidence as err:
        return _not_checked(relation, str(err))
    result = check(bound, batch)
    return _Checked(PropertyOutput.of_result(result), result)


def _check_report(
    declaration: Declaration,
    artifact: AraArtifact,
    registry: RelationRegistry,
    report_path: Path,
    report: ExperimentReport,
) -> _Checked:
    """Check `declaration` on the cases of the experiment report at `report_path`."""

    if report.status == "failed" or report.status == "declined":
        assert report.reason is not None  # the status table requires one
        return _Checked(
            PropertyOutput.unchecked(declaration.kind, None, report.reason.as_no_verdict())
        )
    relation = _routed(declaration, registry)
    if isinstance(relation, _Checked):
        return relation
    assert report.batch is not None  # the status table requires one
    wanted = schema_ref_of(relation.case_model)
    found = report.batch.schema_ref
    if wanted != found:
        return _not_checked(
            relation,
            f"not applicable: the report holds {found.id}@{found.version} cases, "
            f"kind {relation.kind!r} needs {wanted.id}@{wanted.version}",
        )
    view = artifact.for_property(declaration)
    try:
        bound = bind(declaration, view, case_model=relation.case_model, relations=registry)
    except BindingError as err:
        return _Checked(PropertyOutput.unchecked(relation.kind, relation.version, err.no_verdict))
    try:
        batch = load_cases(report_path, relation.case_model)
    except GenerationStopped as stopped:
        return _Checked(
            PropertyOutput.unchecked(
                relation.kind, relation.version, stopped.outcome.reason.as_no_verdict()
            )
        )
    try:
        result = check(bound, batch)
    except ValueError as err:
        # A relation's `observe` refuses a case it cannot place, such as a
        # pair outside the declared domain: the report does not fit the claim.
        raise Abort(
            _exit.USAGE,
            f"{report_path}: the cases do not fit the {relation.kind!r} property "
            f"of claim {declaration.claim_id!r}: {err}",
        ) from err
    return _Checked(PropertyOutput.of_result(result), result)


def _load(ara_dir: Path) -> AraArtifact:
    try:
        return AraArtifact.load(ara_dir, isolate_problems=True)
    except SpecError as err:
        raise Abort(_exit.USAGE, str(err)) from err


def _invalid(declaration: Declaration, detail: str) -> _Checked:
    return _Checked(
        PropertyOutput.unchecked(
            declaration.kind, None, NoVerdict(reason="invalid_declaration", detail=detail)
        )
    )


def _check_claim(
    declarations: Sequence[Declaration], check_one: Callable[[Declaration], _Checked]
) -> tuple[list[_Checked], tuple[str, ...]]:
    """Check one claim's properties, or say why its declaration is invalid.

    A claim is the conjunction of its properties, so one invalid domain means
    the claim that was meant is unknown. No other property may then decide it,
    not even by a violation: every property becomes `NoVerdict`.
    """

    checked: list[_Checked] = []
    invalid: dict[int, str] = {}
    for index, declaration in enumerate(declarations):
        try:
            checked.append(check_one(declaration))
        except DeclarationError as err:
            invalid[index] = str(err)
            checked.append(_invalid(declaration, str(err)))
    if not invalid:
        return checked, ()
    return [
        item
        if index in invalid
        else _invalid(declaration, "not checked: another property of this claim is invalid")
        for index, (declaration, item) in enumerate(zip(declarations, checked, strict=True))
    ], tuple(invalid.values())


def _selected(artifact: AraArtifact, requested: Sequence[str]) -> tuple[str, ...]:
    """The claims to check: the requested ones, or every claim the spec lists, valid or not."""

    if requested:
        selected: list[str] = []
        for claim_id in requested:
            try:
                artifact.claim(claim_id)
            except UnknownClaim as err:
                raise Abort(
                    _exit.USAGE, f"--claim {claim_id!r}: no such claim in logic/claims.md"
                ) from err
            if claim_id not in selected:
                selected.append(claim_id)
        return tuple(selected)
    return artifact.declared_claims()


def run_test(
    ara_dir: Path,
    requested: Sequence[str],
    results: Path | None,
    records_dir: Path | None,
) -> TestOutput:
    """Check the selected claims of the ARA at `ara_dir` and save violated claims' records.

    Raise `Abort` for a usage error or an input file that cannot be used at
    all. A selected claim whose declaration is invalid, and every evidence
    map problem, are part of the result instead, and make its exit code 2.
    The error of an installed relation that cannot be loaded propagates;
    `test_command` maps it to exit code 3.
    """

    if results is not None and len(requested) != 1:
        raise Abort(_exit.USAGE, "--results needs exactly one --claim")
    artifact = _load(ara_dir)
    selected = _selected(artifact, requested)
    registry = RelationRegistry.default()

    check_one: Callable[[Declaration], _Checked]
    if results is None:

        def check_one(declaration: Declaration) -> _Checked:
            return _check_reported(declaration, artifact, registry)

    else:
        try:
            report = read_report(results)
        except ResultFileError as err:
            raise Abort(_exit.USAGE, str(err)) from err
        report_path = results

        def check_one(declaration: Declaration) -> _Checked:
            return _check_report(declaration, artifact, registry, report_path, report)

    declarations = artifact.declarations()
    claims: list[ClaimOutput] = []
    undeclared: list[str] = []
    record_errors: list[str] = []
    for claim_id in selected:
        checked, problems = _check_claim(
            [declaration for declaration in declarations if declaration.claim_id == claim_id],
            check_one,
        )
        problems += tuple(
            problem.detail for problem in artifact.claim_problems if claim_id in problem.claim_ids
        )
        for problem in problems:
            error(f"invalid spec: {problem}")
        if not checked and not problems:
            undeclared.append(claim_id)
            continue
        standing = claim_standing([item.output.outcome for item in checked])
        record: str | None = None
        executed = [item.result for item in checked if item.result is not None]
        if records_dir is not None and any(
            isinstance(result.outcome, Violated) for result in executed
        ):
            try:
                record = str(save_claim_record(claim_id, executed, records_dir))
            except RecordWriteError as err:
                error(str(err))
                record_errors.append(str(err))
        claims.append(
            ClaimOutput(
                claim_id=claim_id,
                standing=standing,
                properties=tuple(item.output for item in checked),
                record=record,
                problems=problems,
            )
        )

    if not requested:
        undeclared = list(artifact.undeclared_claims())
    for found in artifact.evidence_problems:
        error(f"evidence map problem: {found.path}: {found.reason}: {found.detail}")
    if record_errors:
        exit_code = _exit.ERROR
    elif artifact.evidence_problems or any(claim.problems for claim in claims):
        exit_code = _exit.USAGE
    else:
        exit_code = _exit.run_exit_code([claim.standing for claim in claims])
    return TestOutput(
        ara=str(ara_dir),
        results=None if results is None else str(results),
        claims=tuple(claims),
        undeclared=tuple(undeclared),
        evidence_problems=artifact.evidence_problems,
        record_errors=tuple(record_errors),
        exit_code=exit_code,
    )


def test_command(
    ara_dir: Annotated[
        Path,
        typer.Argument(
            exists=True,
            file_okay=False,
            dir_okay=True,
            help="The ARA directory; its aratest/spec.yaml declares the properties.",
        ),
    ],
    claim: Annotated[
        list[str] | None,
        typer.Option("--claim", help="Check only this claim; repeat for several."),
    ] = None,
    results: Annotated[
        Path | None,
        typer.Option(
            "--results",
            help="Check one --claim on the cases of this ExperimentReport JSON file.",
        ),
    ] = None,
    records_dir: Annotated[
        Path,
        typer.Option("--records-dir", help="Where records of violated claims are saved."),
    ] = DEFAULT_RECORDS_DIR,
    no_records: Annotated[
        bool, typer.Option("--no-records", help="Do not save records of violated claims.")
    ] = False,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", help="Print text, or one JSON document.")
    ] = "text",
) -> None:
    """Check every declared property of an ARA's claims.

    Exit 0 when every checked property holds, 1 when one is violated, 2 for
    bad arguments or input files (the claims an invalid declaration or evidence
    map entry does not touch are still checked), 3 for a record that cannot be
    written or a relation that cannot be loaded, 4 when nothing is violated but some
    property is undecided, and 5 when no declared property is selected.
    """

    try:
        output = run_test(ara_dir, claim or (), results, None if no_records else records_dir)
    except Abort as abort:
        error(str(abort))
        raise typer.Exit(abort.code) from abort
    except (EntryPointError, RelationContractError, RelationDigestError) as err:
        error(f"a relation cannot be loaded: {err}")
        raise typer.Exit(_exit.ERROR) from err
    except Exception as err:
        error(f"internal error: {type(err).__qualname__}: {err}")
        raise typer.Exit(_exit.ERROR) from err
    emit(output, output_format)
    raise typer.Exit(output.exit_code)
