"""`aratest continuous`: the continuous testing service's command group.

`dissclaimer` registers `app` under the `aratest.commands` entry-point group
as `continuous`. `start` runs the service in the foreground; `status`,
`stop`, and `findings` read its state directory. Exit codes follow `aratest`:
0 for a normal stop, 2 for a usage or configuration error, and 3 for a
plugin-load, persistence, or internal error, or a session stopped by an
unsafe condition. Findings never change the exit code of `start`.
"""

from __future__ import annotations

import secrets
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final

import typer
from pydantic import BaseModel, TypeAdapter, ValidationError

from aratest.persistence import atomic_publish_exclusive
from dissclaimer.continuous._journal import JournalError, fold, read
from dissclaimer.continuous._models import (
    Event,
    PositiveUsd,
    ServiceConfig,
    StopRequest,
    utc_now,
)
from dissclaimer.continuous._service import (
    ERROR,
    OK,
    USAGE,
    ServiceExit,
    StartOptions,
    start,
)
from dissclaimer.continuous._state_dir import StateDir, make_private_directory
from dissclaimer.continuous._views import findings as findings_view
from dissclaimer.continuous._views import status as status_view

_USD: Final[TypeAdapter[Decimal]] = TypeAdapter(PositiveUsd)
_UNTIL_FORMATS: Final[list[str]] = ["%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M%z"]

app = typer.Typer(
    name="continuous",
    help="Run an experiment agent continuously against an ARA's claims and keep its findings.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)


def _usd(value: str) -> Decimal:
    """A positive, finite amount of US dollars, or a usage error."""

    try:
        return _USD.validate_python(value)
    except ValidationError:
        raise typer.BadParameter(f"{value!r} is not a positive, finite amount of USD") from None


def _say(message: str) -> None:
    typer.echo(message, err=True)


def _fail(code: int, message: str) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(code)


def _emit(model: BaseModel, *, as_json: bool, text: list[str]) -> None:
    if as_json:
        typer.echo(model.model_dump_json(indent=2))
    else:
        typer.echo("\n".join(text))


AraArgument = Annotated[
    Path | None,
    typer.Argument(help="The ARA directory; it names the default state directory."),
]
StateDirOption = Annotated[
    Path | None,
    typer.Option(
        "--state-dir",
        help="The campaign's state directory (default: .aratest/continuous/<ARA name>/).",
    ),
]
JsonOption = Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")]


@app.command("start")
def start_command(
    ara: Annotated[Path, typer.Argument(help="The ARA directory to test.")],
    state_dir: StateDirOption = None,
    agent: Annotated[
        str | None, typer.Option("--agent", help="The installed aratest.agents name.")
    ] = None,
    agent_config: Annotated[
        Path | None,
        typer.Option("--agent-config", help="The agent's YAML or JSON configuration file."),
    ] = None,
    run_usd: Annotated[
        Decimal | None,
        typer.Option(
            "--run-usd", parser=_usd, metavar="USD", help="The budget reserved for each run."
        ),
    ] = None,
    run_timeout: Annotated[
        float | None,
        typer.Option("--run-timeout", min=1.0, help="Seconds one run may take (default 21600)."),
    ] = None,
    budget_usd: Annotated[
        Decimal | None,
        typer.Option(
            "--budget-usd", parser=_usd, metavar="USD", help="The campaign's total budget."
        ),
    ] = None,
    daily_usd: Annotated[
        Decimal | None,
        typer.Option("--daily-usd", parser=_usd, metavar="USD", help="The budget per UTC day."),
    ] = None,
    max_runs: Annotated[
        int | None, typer.Option("--max-runs", min=1, help="Runs to admit in the campaign.")
    ] = None,
    until: Annotated[
        datetime | None,
        typer.Option(
            "--until",
            formats=_UNTIL_FORMATS,
            help="Stop admitting at this time, with its UTC offset (2026-10-02T09:00+0000).",
        ),
    ] = None,
    jobs: Annotated[
        int | None, typer.Option("--jobs", min=1, help="Runs in flight at once (default 1).")
    ] = None,
    claim: Annotated[
        list[str] | None, typer.Option("--claim", help="Run only this claim (repeatable).")
    ] = None,
    family: Annotated[
        list[str] | None, typer.Option("--family", help="Run only this family (repeatable).")
    ] = None,
    reset_retired: Annotated[
        bool, typer.Option("--reset-retired", help="Return retired bindings to the pool.")
    ] = False,
    confirm_cleanup: Annotated[
        list[str] | None,
        typer.Option(
            "--confirm-cleanup",
            help="State that this run's external work (its container) is gone (repeatable).",
        ),
    ] = None,
) -> None:
    """Create or resume a campaign and run it in the foreground until a stop condition holds."""

    options = StartOptions(
        ara=ara,
        state_dir=state_dir,
        agent=agent,
        agent_config=agent_config,
        run_usd=run_usd,
        run_timeout=run_timeout,
        budget_usd=budget_usd,
        daily_usd=daily_usd,
        max_runs=max_runs,
        until=until,
        jobs=jobs,
        claims=tuple(claim or ()),
        families=tuple(family or ()),
        reset_retired=reset_retired,
        confirm_cleanup=tuple(confirm_cleanup or ()),
    )
    try:
        code = start(options, _say)
    except ServiceExit as error:
        raise _fail(error.code, str(error)) from None
    except Exception as error:
        raise _fail(ERROR, f"internal error ({type(error).__name__}): {error}") from None
    raise typer.Exit(code)


def _existing(ara: Path | None, state_dir: Path | None) -> StateDir:
    located = StateDir.locate(state_dir, ara)
    if located is None:
        raise _fail(USAGE, "give the ARA or --state-dir")
    if not located.exists():
        raise _fail(USAGE, f"{located.root} is not a continuous service state directory")
    return located


def _load(located: StateDir) -> tuple[ServiceConfig, tuple[Event, ...]]:
    try:
        config = ServiceConfig.model_validate_json(located.service.read_text(encoding="utf-8"))
        events = read(located.journal, repair=False)
    except JournalError as error:
        raise _fail(ERROR, f"the journal is corrupt: {error}") from None
    except (OSError, ValidationError) as error:
        raise _fail(ERROR, f"the service state cannot be read: {error}") from None
    return config, events


@app.command("status")
def status_command(
    ara: AraArgument = None, state_dir: StateDirOption = None, as_json: JsonOption = False
) -> None:
    """Show budget used and reserved, runs by status, the binding pool, and finding counts."""

    located = _existing(ara, state_dir)
    config, events = _load(located)
    output = status_view(located, config, fold(events))
    limits = output.limits
    text = [
        f"state: {output.state_dir} ({'running' if output.running else 'not running'})",
        f"ARA: {output.ara_path}",
        f"agent: {output.agent}; run budget {output.run_usd} USD; jobs {output.jobs}",
        f"charged: {output.charged_usd} USD; reserved: {output.reserved_usd} USD; "
        f"budget {limits.budget_usd or '-'}, daily {limits.daily_usd or '-'}, "
        f"max runs {limits.max_runs or '-'}, until {limits.until or '-'}",
        f"runs admitted: {output.runs_admitted}; by status: "
        + (", ".join(f"{k} {v}" for k, v in sorted(output.runs_by_status.items())) or "none"),
        f"cumulative checks over accepted complete runs: {output.cumulative_runs_included} "
        f"included, {output.cumulative_runs_excluded} excluded",
    ]
    text += [
        f"in flight: {run.run_id} {run.claim_id}/{run.family_id} ({run.phase})"
        for run in output.in_flight
    ]
    text += [
        f"cleanup unresolved: {run_id} (confirm with start --confirm-cleanup {run_id})"
        for run_id in output.cleanup_unresolved
    ]
    text += [
        f"retired: {item.key.claim_id}/{item.key.family_id} ({item.reason})"
        for item in output.retired
    ]
    text += [
        f"unschedulable: {item.key.claim_id}/{item.key.family_id}: {item.reason}"
        for item in output.plan.unschedulable
    ]
    text += [
        f"not checked: {item.claim_id} {item.kind} under {item.key.family_id}: "
        f"{item.reason} ({item.detail})"
        for item in output.plan.skipped
    ]
    text += [
        f"no families: {claim_id} (check it with `aratest test`)"
        for claim_id in output.plan.claims_without_families
    ]
    text.append(
        "findings: "
        + (", ".join(f"{k} {v}" for k, v in sorted(output.findings_by_scope.items())) or "none")
    )
    if output.last_stop is not None:
        text.append(f"last stop: {output.last_stop}")
    text.append(
        "note: the campaign identity covers the claims, the spec, and the evidence it maps, "
        "not the rest of the ARA; start a new campaign after editing the ARA's code"
    )
    _emit(output, as_json=as_json, text=text)


@app.command("stop")
def stop_command(
    ara: AraArgument = None,
    state_dir: StateDirOption = None,
    now: Annotated[bool, typer.Option("--now", help="Also cancel the runs in flight.")] = False,
) -> None:
    """Ask the running service to stop admitting work, and with --now to cancel its runs."""

    located = _existing(ara, state_dir)
    if not located.running():
        typer.echo("no service is running; nothing was written")
        raise typer.Exit(OK)
    _, events = _load(located)
    state = fold(events)
    if state.session_seq is None:
        raise _fail(ERROR, "the running service has not journaled its session yet; retry")
    request = StopRequest(
        nonce=secrets.token_hex(32), session_seq=state.session_seq, now=now, requested_at=utc_now()
    )
    make_private_directory(located.stop)
    path = located.stop / f"{request.nonce}.json"
    try:
        atomic_publish_exclusive(path, request.model_dump_json(indent=2).encode("utf-8"))
    except OSError as error:
        raise _fail(ERROR, f"cannot write the stop request: {error}") from None
    typer.echo(f"stop requested ({'cancel runs in flight' if now else 'drain'}): {path}")


@app.command("findings")
def findings_command(
    ara: AraArgument = None, state_dir: StateDirOption = None, as_json: JsonOption = False
) -> None:
    """List deduplicated findings, their records, and how to replay each without dissclaimer."""

    located = _existing(ara, state_dir)
    _, events = _load(located)
    output = findings_view(located, fold(events))
    text: list[str] = []
    for finding in output.findings:
        text += [
            f"{finding.finding_id} [{finding.scope}] claim {finding.claim_id} {finding.kind} "
            f"under {finding.family_id}: violated in {finding.violated_runs} of "
            f"{finding.checked_runs} checked runs",
            f"  first:  {finding.replay_first}",
            f"  latest: {finding.replay_latest}",
        ]
        text += [f"  supporting files: {path}" for path in finding.supporting_files]
    _emit(output, as_json=as_json, text=text or ["no findings"])
