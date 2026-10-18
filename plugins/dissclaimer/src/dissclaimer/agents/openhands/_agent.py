"""`OpenHandsAgent`: run one experiment request in OpenHands and publish its terminal report.

The run directory, the parent of `request.output_path`, belongs to this run
alone. The agent writes exactly these there, and nothing else on the host:

- the report at `request.output_path`;
- its supporting files under `<report name>.support/`: the files the report
  references, and the host-written OpenHands event export
  `openhands-events.jsonl`, which the report never references;
- the host-only `workspace.json` and `usage.json`;
- a private staging directory that is removed before `run` returns.

The event export is host-owned, not trusted: its content comes from a
container that model-written code controls. The model's own support archive
may not use its name.

The ARA is mounted read-only into the container and never written.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import threading
from pathlib import Path
from typing import Final

from aratest.experiments import (
    ExperimentReport,
    ExperimentRequest,
    FileRef,
    OutputPathOccupied,
    OutputPathRejected,
    require_fresh_output,
    write_report_atomically,
)
from aratest.persistence import fsync_directory
from dissclaimer.agents.openhands._config import OpenHandsAgentConfig
from dissclaimer.agents.openhands._events import EVENT_LOG_NAME, EventLogRecord, EventLogStatus
from dissclaimer.agents.openhands._finalize import (
    SupportRejected,
    SupportVerified,
    finalize,
    report_validator,
)
from dissclaimer.agents.openhands._provider import cache_volumes, require_provider
from dissclaimer.agents.openhands._state import (
    RESERVED_NAMES,
    UsageAccounting,
    UsageRecord,
    publish_usage,
    update_workspace_event_log,
    usage_record,
)
from dissclaimer.agents.openhands._support import (
    ArchiveLimits,
    ArchiveRejected,
    extract_archive,
    read_single_file,
)
from dissclaimer.agents.openhands._task import DRAFT_NAME, SUPPORT_NAME, task_message

_DOCKER_SOCKETS: Final[tuple[Path, ...]] = (Path("/var/run/docker.sock"), Path("/run/docker.sock"))
_UNMOUNTABLE: Final[frozenset[str]] = frozenset({":", "\n", "\r", "\x00"})


class OpenHandsAgentError(Exception):
    """An OpenHands agent failure that is not a generation outcome."""


class RequestRejected(OpenHandsAgentError):
    """A request the agent refuses before starting anything: an unsafe path or schema."""


class OperationalFailure(OpenHandsAgentError):
    """The run is not settled: publication, billing-mode accounting or cleanup failed.

    `report_path` is the published report, or `None`. `accounting` retains
    `subscription` for known token usage without a measured dollar bill,
    and is `unknown` when native final accounting could not be established.
    `cleanup` is `unresolved` when the container may still exist; `host_errors`
    holds persistence and staging errors. Dispatch must wait for reconciliation.
    """

    def __init__(
        self,
        *,
        report_path: Path | None,
        accounting: UsageAccounting,
        cleanup: str,
        host_errors: tuple[BaseException, ...],
    ) -> None:
        causes = [f"accounting {accounting}", f"cleanup {cleanup}"]
        causes += [f"publication failed ({type(error).__name__})" for error in host_errors]
        where = "no report was published" if report_path is None else f"report at {report_path}"
        super().__init__(f"the run is not settled: {', '.join(causes)}; {where}")
        self.report_path = report_path
        self.accounting = accounting
        self.cleanup = cleanup
        self.host_errors = host_errors


def _mountable_input(input_path: Path, run_directory: Path) -> Path:
    """Resolve a read-only input mount without exposing the home directory or sockets."""

    try:
        ara = input_path.resolve(strict=True)
    except OSError as error:
        raise RequestRejected(
            f"the input path cannot be resolved ({type(error).__name__})"
        ) from error
    if not ara.is_dir():
        raise RequestRejected("the input path is not a directory")
    if set(str(ara)) & _UNMOUNTABLE:
        raise RequestRejected("the input path holds a character a Docker volume cannot encode")
    if run_directory.is_relative_to(ara) or ara.is_relative_to(run_directory):
        raise RequestRejected("the run directory and the input must not contain each other")
    try:
        home = Path.home().resolve()
    except RuntimeError:
        home = None
    if home is not None and home.is_relative_to(ara):
        raise RequestRejected("the input path contains the home directory and its credentials")
    for socket in _DOCKER_SOCKETS:
        if socket.resolve().is_relative_to(ara):
            raise RequestRejected("the input path contains the Docker socket")
    for directory, _, files in os.walk(ara):
        for name in files:
            if stat.S_ISSOCK(os.lstat(os.path.join(directory, name)).st_mode):
                raise RequestRejected("the input holds a socket, which a mount would expose")
    return ara


def _fresh(path: Path) -> None:
    try:
        path.lstat()
    except FileNotFoundError:
        return
    raise OutputPathOccupied(path, "something already exists at a path this run must create")


def _prepare(request: ExperimentRequest) -> tuple[Path, Path, Path]:
    """The output path, its support directory, and the mountable ARA; refuse anything unsafe."""

    output = require_fresh_output(request.output_path)
    run_directory = output.parent
    if run_directory.resolve(strict=True) != run_directory:
        raise RequestRejected("the run directory path must be fully resolved")
    if output.name in RESERVED_NAMES:
        raise RequestRejected(f"the report cannot be named {output.name}: the name is reserved")
    support = run_directory / f"{output.name}.support"
    for path in (support, *(run_directory / name for name in sorted(RESERVED_NAMES))):
        _fresh(path)
    return output, support, _mountable_input(request.ara_path, run_directory)


def _support(
    archive: Path | None,
    problem: str,
    staging: Path,
    directory_name: str,
    limits: ArchiveLimits,
    forbidden: tuple[bytes, ...],
) -> SupportVerified | SupportRejected:
    if archive is None:
        if problem:
            return SupportRejected(detail=problem)
        return SupportVerified(directory_name=directory_name, files=())
    destination = staging / SUPPORT_NAME
    destination.mkdir(mode=0o700)
    try:
        with archive.open("rb") as stream:
            files = extract_archive(
                stream,
                destination,
                limits,
                strip_root=SUPPORT_NAME,
                forbidden=forbidden,
                reserved=frozenset({EVENT_LOG_NAME}),
            )
    except ArchiveRejected as error:
        return SupportRejected(detail=error.detail)
    return SupportVerified(directory_name=directory_name, files=files)


def _draft(archive: Path | None, problem: str, max_bytes: int) -> tuple[bytes | None, str]:
    if archive is None:
        return None, problem or "the model wrote no draft report"
    try:
        with archive.open("rb") as stream:
            return read_single_file(stream, DRAFT_NAME, max_bytes), ""
    except ArchiveRejected as error:
        return None, f"the draft report was refused: {error.detail}"


def _publish_support(files: tuple[FileRef, ...], staged: Path, support: Path) -> None:
    """Publish exactly the verified references into the fresh directory `support`.

    The caller created `support`; nothing is ever replaced.
    """

    prefix = f"{support.name}/"
    directories = {support}
    for ref in files:
        relative = ref.path.removeprefix(prefix)
        target = support / relative
        current = support
        for part in Path(relative).parts[:-1]:
            current = current / part
            if current not in directories:
                os.mkdir(current, 0o700)
                directories.add(current)
        os.link(staged / relative, target, follow_symlinks=False)
    for directory in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        fsync_directory(directory)
    fsync_directory(support.parent)


def _publish_event_log(staged: Path, support: Path) -> None:
    """Hard-link the staged event file into `support` without replacement, and sync it."""

    os.link(staged, support / EVENT_LOG_NAME, follow_symlinks=False)
    fsync_directory(support)
    fsync_directory(support.parent)


def _with_status(record: EventLogRecord, status: EventLogStatus) -> EventLogRecord:
    return EventLogRecord.model_validate({**record.model_dump(), "status": status})


def _settle_run(
    staging: Path,
    *,
    report_path: Path | None,
    usage: UsageRecord | None,
    cleanup: str,
    host_errors: tuple[BaseException, ...],
    failure: BaseException | None,
) -> None:
    errors = list(host_errors)
    cleanup_failed = False
    try:
        shutil.rmtree(staging)
    except OSError as error:
        errors.append(error)
        cleanup_failed = True
    accounting: UsageAccounting = "unknown" if usage is None else usage.accounting
    if isinstance(failure, OperationalFailure):
        if not cleanup_failed and not host_errors:
            raise failure
        errors.extend(failure.host_errors)
        report_path = failure.report_path if failure.report_path is not None else report_path
        accounting = failure.accounting
        cleanup = failure.cleanup
    elif failure is not None:
        if not cleanup_failed and not host_errors and cleanup != "unresolved":
            raise failure
        errors.append(failure)
    if errors or accounting == "unknown" or cleanup == "unresolved":
        raise OperationalFailure(
            report_path=report_path,
            accounting=accounting,
            cleanup=cleanup,
            host_errors=tuple(errors),
        ) from failure


class OpenHandsAgent:
    """An `ExperimentAgent` that runs each request in a fresh OpenHands Docker workspace.

    Build one with `create_agent`. It also implements `CancellableAgent`:
    `request_cancel` stops the current run, which still publishes a report.
    """

    def __init__(self, config: OpenHandsAgentConfig) -> None:
        self._config = config
        self._cancel = threading.Event()

    @property
    def config(self) -> OpenHandsAgentConfig:
        """The validated configuration."""

        return self._config

    def request_cancel(self) -> None:
        """Ask the running `run` to stop; idempotent, nonblocking, safe from a signal handler.

        The request is sticky: a `run` started afterwards on this agent stops
        at its first poll, so a late cancellation is never lost.
        """

        self._cancel.set()

    def run(self, request: ExperimentRequest) -> Path:
        """Run `request` in OpenHands, publish its terminal report, and return its path.

        Before anything starts, raise `OutputPathRejected` or
        `OutputPathOccupied` for an unusable output path or an occupied
        support or host-state path, `RequestRejected` for an ARA that cannot
        be mounted safely or an output schema that is not self-contained,
        and `AgentConfigError` when the provider authorization is no longer configured.

        Every generation outcome, including a failed workspace start, a
        stopped run, and an unusable draft, is published as a terminal
        report. Raise `OperationalFailure` after publication when native
        accounting, container removal or private staging removal is unresolved,
        or when publication failed; a report then is not a settled result.
        A withheld or truncated event export does not change accounting, but
        subscription execution refuses recorded RPC failures. An export
        that could not be linked into the support directory is recorded as
        `publish_failed` in
        `workspace.json` and raises `OperationalFailure` after an otherwise
        valid report is published. One that could not be staged before
        teardown raises `OperationalFailure` with no report published and no
        event record.
        """

        output, support_path, ara = _prepare(request)
        try:
            validator = report_validator(request.output_schema)
        except ValueError as error:
            raise RequestRejected(str(error)) from error
        secret = require_provider(
            self._config.llm.env_prefix,
            os.environ,
            credential_safety=self._config.credential_safety,
        )
        cache_volumes(self._config.runtime.cache_mounts, protected=(ara, output.parent))
        forbidden_text: tuple[str, ...] = (secret,)
        os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
        from dissclaimer.agents.openhands._session import OpenHandsSession

        limits = self._config.output_limits
        staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.staging-", dir=output.parent))
        session: OpenHandsSession | None = None
        usage: UsageRecord | None = None
        errors: tuple[BaseException, ...] = ()
        published = False
        failure: BaseException | None = None
        try:
            session = OpenHandsSession(
                self._config,
                ara_path=ara,
                run_directory=output.parent,
                staging=staging,
                cancel=self._cancel,
                forbidden=forbidden_text,
            )
            forbidden_text = session.known_credentials
            try:
                with session:
                    outcome = session.run(task_message(request, self._config))
                    usage = usage_record(
                        cost_usd=outcome.cost_usd,
                        tokens=outcome.tokens,
                        max_cost_usd=self._config.budget.max_cost_usd,
                        wall_seconds=outcome.wall_seconds,
                        stop=outcome.stop.kind,
                        accounting_trusted=outcome.stop.accounting != "unresolved",
                        detail=outcome.stop.detail,
                        billing_mode=self._config.credential_safety.billing_mode,
                        native_cost_estimate_usd=outcome.native_cost_estimate_usd,
                    )
            except OSError as error:
                raise OperationalFailure(
                    report_path=None,
                    accounting="unknown" if usage is None else usage.accounting,
                    cleanup=session.cleanup,
                    host_errors=(error,),
                ) from error
            draft, missing = _draft(
                outcome.draft_archive, outcome.draft_problem, limits.max_report_bytes
            )
            support = _support(
                outcome.support_archive,
                outcome.support_problem,
                staging,
                support_path.name,
                ArchiveLimits(
                    max_files=limits.max_support_files, max_bytes=limits.max_support_bytes
                ),
                tuple(text.encode("utf-8") for text in forbidden_text),
            )
            report = finalize(
                draft,
                outcome.stop,
                validator,
                support,
                missing_draft=missing,
                forbidden=forbidden_text,
            )
            errors, published = self._publish(
                report, usage, outcome.event_log, staging, support_path, output
            )
        except BaseException as error:
            failure = error
        finally:
            _settle_run(
                staging,
                report_path=output if published else None,
                usage=usage,
                cleanup="not_started" if session is None else session.cleanup,
                host_errors=errors,
                failure=failure,
            )
        return output

    def _publish(
        self,
        report: ExperimentReport,
        usage: UsageRecord,
        event_log: EventLogRecord | None,
        staging: Path,
        support_path: Path,
        output: Path,
    ) -> tuple[tuple[BaseException, ...], bool]:
        """Publish usage, support, the event file, then the report; return the errors and its fate.

        The support directory is created fresh here, once, when the report
        references files or a `staged` event file needs it. The report is
        never published when its own support could not be, but an event file
        that cannot be published does not hold back an otherwise publishable
        report: its record becomes `publish_failed` and the error is
        returned. Once the event file is linked and synced its record becomes
        `published`, and `workspace.json` is updated before the report is
        published. A failure of that update is returned as an error, and the
        record on disk may then still say `staged`.
        """

        errors: list[BaseException] = []
        try:
            publish_usage(output.parent, usage)
        except OSError as error:
            errors.append(error)
        log_staged = event_log is not None and event_log.status == "staged"
        support_published = True
        directory_ready = False
        if report.supporting_files or log_staged:
            try:
                os.mkdir(support_path, 0o700)
                directory_ready = True
            except OSError as error:
                errors.append(error)
                support_published = not report.supporting_files
        if report.supporting_files and directory_ready:
            try:
                _publish_support(report.supporting_files, staging / SUPPORT_NAME, support_path)
            except OSError as error:
                errors.append(error)
                support_published = False
        if event_log is not None and log_staged:
            status: EventLogStatus = "publish_failed"
            if directory_ready:
                try:
                    _publish_event_log(staging / EVENT_LOG_NAME, support_path)
                    status = "published"
                except OSError as error:
                    errors.append(error)
            try:
                update_workspace_event_log(output.parent, _with_status(event_log, status))
            except (OSError, ValueError) as error:
                errors.append(error)
        if not support_published:
            return tuple(errors), False
        try:
            write_report_atomically(report, output)
        except (OSError, ValueError, OutputPathRejected) as error:
            errors.append(error)
            return tuple(errors), False
        return tuple(errors), True
