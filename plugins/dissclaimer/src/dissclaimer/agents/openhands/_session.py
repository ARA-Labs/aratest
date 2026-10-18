"""One OpenHands run in a Docker workspace, from container start to confirmed removal.

`OpenHandsSession` is the only module that imports the OpenHands SDK, and it
is imported lazily, after the SDK banner is suppressed. A session:

1. validates the provider environment, loads the native model and applies
   typed capability overrides; subscription execution checks its exact SDK
   endpoint before any container or model launch;
2. records `workspace.json` as `starting`, starts the pinned agent-server
   image with the ARA mounted read-only at `/ara`, no other host mount and
   no forwarded environment, records its ID, creates the configured native
   agent, sends the task and triggers the run without blocking;
3. polls remote status and billing-mode usage (metered cost or subscription
   tokens), and asks the budget policy after every poll; a terminal status
   ends the run, and a policy stop interrupts the conversation and waits, at most 120 seconds
   in all, for remote work to stop;
4. collects the conversation's events on a daemon thread with one 30-second
   deadline in all: a snapshot of the SDK's event cache, then another after
   reconciling the cache with the server, each serialized, screened for the
   provider key, and cut to `max_event_log_bytes` (see `_events`); the
   latest snapshot prepared by the deadline is used and late results are
   ignored. A terminal error stop is refined from the last
   `ConversationErrorEvent` code in that snapshot. The session then closes the
   remote conversation before freezing or removing its server;
5. freezes every process in the container (`docker pause`), copies the
   fixed draft and support paths out as tar streams under byte limits,
   stages the prepared event file in the staging directory and records it
   in `workspace.json`, and force-removes the container, confirming with
   Docker that it is gone.

Event collection is best effort: it adds at most 30 seconds and never changes
whether independently proven final accounting is trusted. RPC failures remain
diagnostics. The collector never writes after teardown.

Stops are classified from typed status values and error codes, never from
exception messages, and details name exception types only, so no provider
message, which could echo a credential, reaches a report.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from types import TracebackType
from typing import Annotated, Any, Final, Literal, Self, TypeVar

import httpx  # noqa: TID251 — SDK loopback transport only; never a provider client.
from openhands.sdk import (
    LLM,
    Agent,
    ConversationExecutionStatus,
    ConversationStats,
    RemoteConversation,
    TokenUsage,
    Tool,
)
from openhands.sdk.event import MessageEvent
from openhands.sdk.event.conversation_error import ConversationErrorEvent
from openhands.sdk.llm.utils.metrics import Cost, ResponseLatency
from openhands.sdk.security import ConfirmationPolicyBase, NeverConfirm
from openhands.sdk.tool.builtins import FinishTool
from openhands.sdk.workspace import RemoteWorkspace
from openhands.tools.file_editor import FileEditorTool
from openhands.tools.preset.default import get_default_agent
from openhands.workspace import DockerWorkspace
from pydantic import BaseModel, Field, InstanceOf, TypeAdapter

from dissclaimer.agents.openhands import _docker
from dissclaimer.agents.openhands._budget import (
    AccountingState,
    CostObservation,
    StopCause,
    accounting_problem,
    decide,
)
from dissclaimer.agents.openhands._config import BillingMode, OpenHandsAgentConfig
from dissclaimer.agents.openhands._events import (
    EVENT_LOG_NAME,
    EventLogRecord,
    EventLogRefresh,
    EventLogSource,
    PreparedEventLog,
    prepare_event_log,
    unavailable_record,
    write_event_log,
)
from dissclaimer.agents.openhands._finalize import SessionStop, StopKind
from dissclaimer.agents.openhands._provider import (
    cache_volumes,
    require_provider,
    require_subscription_endpoint,
)
from dissclaimer.agents.openhands._state import WorkspaceRecord, write_workspace
from dissclaimer.agents.openhands._task import ARA_MOUNT, DRAFT_PATH, SUPPORT_PATH

_SETTLE_SECONDS: Final[float] = 120.0
_COLLECT_SECONDS: Final[float] = 30.0
_RETRIEVE_SECONDS: Final[float] = 120.0
_PREPARATION_TIMED_OUT: Final[str] = "preparation_timed_out"
_SNAPSHOT_FAILED: Final[str] = "snapshot_failed"
_ARCHIVE_OVERHEAD_BYTES: Final[int] = 1 << 16
_MAX_ITERATIONS_CODE: Final[str] = "MaxIterationsReached"
_PROVIDER_REJECTION_CODES: Final[frozenset[str]] = frozenset(
    {
        "LLMRateLimitError",
        "LLMAuthenticationError",
        "PermissionDeniedError",
        "BudgetExceededError",
    }
)
_NATIVE_RESPONSES: Final[TypeAdapter[list[ResponseLatency]]] = TypeAdapter(list[ResponseLatency])
_NATIVE_TOKEN_USAGES: Final[TypeAdapter[list[TokenUsage]]] = TypeAdapter(list[TokenUsage])
_NATIVE_COSTS: Final[TypeAdapter[list[Cost]]] = TypeAdapter(list[Cost])
_NATIVE_COST_ESTIMATE: Final[TypeAdapter[float]] = TypeAdapter(
    Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]
)
_TERMINAL: Final[frozenset[str]] = frozenset(
    {
        ConversationExecutionStatus.FINISHED.value,
        ConversationExecutionStatus.ERROR.value,
        ConversationExecutionStatus.STUCK.value,
    }
)
_ABANDONED: Final[frozenset[str]] = frozenset(
    {
        ConversationExecutionStatus.PAUSED.value,
        ConversationExecutionStatus.WAITING_FOR_CONFIRMATION.value,
        ConversationExecutionStatus.DELETING.value,
    }
)
_STOP_KINDS: Final[Mapping[StopCause, StopKind]] = {
    "cost_exhausted": "cost_exhausted",
    "wall_timeout": "wall_timeout",
    "cancelled": "cancelled",
    "accounting_failed": "accounting_failed",
}

CleanupState = Literal["not_started", "removed", "unresolved"]
"""Whether the container is confirmed gone (`removed`), was never created, or may remain."""
_T = TypeVar("_T")


class _DeadlineTransport(httpx.HTTPTransport):
    """Keep HTTPX's wire protocol, but refuse late requests to the owned loopback server."""

    def __init__(self, deadline: float) -> None:
        super().__init__(trust_env=False, retries=0)
        self.deadline = deadline
        self.scope = threading.local()
        self._closed = False

    def close(self) -> None:
        self._closed = True
        super().close()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        deadline = getattr(self.scope, "deadline", self.deadline)
        cancelled = getattr(self.scope, "cancelled", None)
        if self._closed or (cancelled is not None and cancelled.is_set()):
            raise TimeoutError("the native operation was cancelled")
        if request.url.scheme != "http" or request.url.host != "127.0.0.1":
            raise RuntimeError("the owned transport only permits the authenticated loopback server")
        remaining = _docker.execution_timeout(deadline=deadline, now=time.monotonic(), limit=600.0)
        configured = request.extensions.get("timeout", {})
        request.extensions["timeout"] = {
            kind: min(remaining, value) if value is not None else remaining
            for kind, value in configured.items()
        } or dict.fromkeys(("connect", "read", "write", "pool"), remaining)
        response = super().handle_request(request)
        if (
            self._closed
            or time.monotonic() >= deadline
            or (cancelled is not None and cancelled.is_set())
        ):
            response.close()
            raise TimeoutError("the native operation exceeded its deadline")
        return response


def _disable_callbacks(conversation: RemoteConversation) -> None:
    """Detach SDK callback/reconnect work before abandoning a readiness wait or removing its server."""

    client = getattr(conversation, "_ws_client", None)
    if client is not None:
        client.callback = lambda event: None
        client.on_reconnect = None
        client._stop.set()


class _OwnedDockerWorkspace(DockerWorkspace):
    """An owned, authenticated loopback launcher retaining SDK health and workspace APIs."""

    tmpfs_size_mb: Annotated[int, Field(gt=0, le=4096)] = 1024
    gpu_devices: tuple[int, ...] | None = None
    launch_timeout: float = 60.0
    request_timeout: float = 10.0
    shm_size_mb: int | None = None
    fixed_environment: dict[str, str] = Field(default_factory=dict)
    container_name: str
    cidfile: Path = Field(exclude=True, repr=False)
    launch_state: Callable[[str | None, bool], None] = Field(exclude=True, repr=False)
    api_key: str | None = Field(default=None, exclude=True, repr=False)
    execution_deadline: float = Field(exclude=True, repr=False)
    transport: InstanceOf[_DeadlineTransport] = Field(exclude=True, repr=False)

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                base_url=self.host,
                headers=self._headers,
                timeout=httpx.Timeout(
                    connect=self.request_timeout,
                    read=self.read_timeout,
                    write=self.request_timeout,
                    pool=self.request_timeout,
                ),
                transport=self.transport,
                trust_env=False,
            )
        return self._client

    def _start_container(self, image: str, context: Any) -> None:
        if self.api_key is None or self.forward_env or self.extra_ports:
            raise RuntimeError(
                "the owned launcher requires isolated authentication and one server port"
            )
        self._image_name = image
        self.host_port = _docker.loopback_port() if self.host_port is None else int(self.host_port)
        self._container_id = _docker.start_workspace(
            image=image,
            platform=self.platform,
            host_port=self.host_port,
            volumes=self.volumes,
            environment=self.fixed_environment,
            enable_gpu=self.enable_gpu,
            gpu_devices=self.gpu_devices,
            network=self.network,
            tmpfs_size_mb=self.tmpfs_size_mb,
            container_name=self.container_name,
            cidfile=self.cidfile,
            session_api_key=self.api_key,
            on_state=self.launch_state,
            execution_deadline=self.execution_deadline,
            launch_timeout=self.launch_timeout,
            shm_size_mb=self.shm_size_mb,
        )
        object.__setattr__(self, "host", f"http://127.0.0.1:{self.host_port}")
        self._wait_for_health(timeout=self.health_check_timeout)
        _docker.execution_timeout(deadline=self.execution_deadline, now=time.monotonic(), limit=1.0)
        RemoteWorkspace.model_post_init(self, context)

    def _wait_for_health(self, *, timeout: float) -> None:
        """Use the SDK health endpoint without its unbounded Docker inspect/log subprocesses."""

        deadline = min(self.execution_deadline, time.monotonic() + timeout)
        health_url = f"{self.host.rstrip('/')}/health"
        while True:
            remaining = _docker.execution_timeout(
                deadline=deadline, now=time.monotonic(), limit=1.0
            )
            previous = getattr(self.transport.scope, "deadline", self.execution_deadline)
            self.transport.scope.deadline = min(deadline, time.monotonic() + remaining)
            try:
                response = self.client.get(health_url)
                if 200 <= response.status_code < 300:
                    return
            except (OSError, httpx.RequestError):
                pass
            finally:
                self.transport.scope.deadline = previous
            assert self._container_id is not None
            if _docker.container_running(self._container_id, execution_deadline=deadline) is False:
                raise RuntimeError("the owned server stopped before becoming healthy")
            time.sleep(
                _docker.execution_timeout(deadline=deadline, now=time.monotonic(), limit=1.0)
            )

    def cleanup(self) -> None:
        """Leave container removal to the session, which confirms it."""

        self._stop_logs.set()


class SessionOutcome(BaseModel, frozen=True, extra="forbid"):
    """What a session observed and retrieved, and the state it left the container in.

    `cost_usd` is the final trusted metered cost, or `None` for subscription
    or unresolved accounting. `native_cost_estimate_usd` separately preserves
    a valid subscription SDK estimate; `tokens` is the last observed count.
    `draft_archive` and `support_archive` are tar streams copied from the frozen container
    into the staging directory. `None` with an empty problem means the path
    did not exist in the container; a nonempty problem says why nothing
    usable could be copied. `event_log` is the event export's record; a
    `staged` one has its file at `EVENT_LOG_NAME` in the staging directory.
    `None` means no conversation object existed to export from.
    """

    stop: SessionStop
    cost_usd: float | None
    native_cost_estimate_usd: float | None = None
    tokens: int | None
    wall_seconds: float
    draft_archive: Path | None
    draft_problem: str
    support_archive: Path | None
    support_problem: str
    cleanup: CleanupState
    container_id: str | None
    event_log: EventLogRecord | None


class _Snapshot(BaseModel, frozen=True, extra="forbid"):
    """One prepared snapshot of the event cache and the last error code it held."""

    prepared: PreparedEventLog
    error_code: str | None
    native_recovery: bool = False


class _Selection(BaseModel, frozen=True, extra="forbid"):
    """The snapshot chosen at the collection deadline, or why none could be used."""

    refresh: EventLogRefresh
    source: EventLogSource | None
    snapshot: _Snapshot | None
    detail: str
    native_recovery: bool = False


def _failed_snapshot(error: Exception) -> _Snapshot:
    return _Snapshot(
        prepared=PreparedEventLog(
            outcome="unavailable",
            events_seen=0,
            events_written=0,
            sha256=None,
            detail=f"{_SNAPSHOT_FAILED} ({type(error).__name__})",
        ),
        error_code=None,
    )


class _Collection:
    """The handoff between the event collector thread and the session thread.

    The collector offers each completed result under the lock; the session
    reads them once at the deadline and closes the handoff, after which
    late offers are dropped. Only this lock is shared, never the SDK's.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._closed = False
        self._cached: _Snapshot | None = None
        self._replacement: _Snapshot | None = None
        self._refresh_started = False
        self._refresh: EventLogRefresh | None = None
        self._native_recovery = False
        self.done = threading.Event()

    def offer(self, snapshot: _Snapshot, source: EventLogSource) -> None:
        with self._lock:
            if self._closed:
                return
            self._native_recovery = self._native_recovery or snapshot.native_recovery
            if source == "cached":
                self._cached = snapshot
            else:
                self._replacement = snapshot

    def refreshing(self) -> None:
        with self._lock:
            self._refresh_started = True

    def refreshed(self, refresh: EventLogRefresh) -> None:
        with self._lock:
            if not self._closed:
                self._refresh = refresh

    def select(self) -> _Selection:
        """Close the handoff and choose the latest usable result offered so far."""

        with self._lock:
            self._closed = True
            cached, replacement = self._cached, self._replacement
            refresh = self._refresh
            native_recovery = self._native_recovery
            if refresh is None:
                refresh = "timed_out" if self._refresh_started else "not_attempted"
        if replacement is not None and replacement.prepared.outcome != "unavailable":
            return _Selection(
                refresh=refresh,
                source="after_refresh",
                snapshot=replacement,
                detail="",
                native_recovery=native_recovery,
            )
        detail = ""
        if refresh == "returned":
            detail = (
                replacement.prepared.detail if replacement is not None else _PREPARATION_TIMED_OUT
            )
        if cached is not None and cached.prepared.outcome != "unavailable":
            return _Selection(
                refresh=refresh,
                source="cached",
                snapshot=cached,
                detail=detail,
                native_recovery=native_recovery,
            )
        if cached is None and refresh == "not_attempted":
            detail = _PREPARATION_TIMED_OUT
        return _Selection(
            refresh=refresh,
            source=None,
            snapshot=cached,
            detail=detail,
            native_recovery=native_recovery,
        )


def _observation(
    info: Mapping[str, object], now: float, *, billing_mode: BillingMode = "metered"
) -> CostObservation:
    """Accumulated native usage, without allowing SDK prices to erase subscription tokens."""

    stats = info.get("stats")
    if not isinstance(stats, Mapping):
        return CostObservation(cost_usd=None, tokens=None, observed_at=now)
    metrics = stats.get("usage_to_metrics")
    if not isinstance(metrics, Mapping) or not metrics:
        return CostObservation(cost_usd=None, tokens=None, observed_at=now)
    if billing_mode == "subscription":
        completed = _status(info) in _TERMINAL or _status(info) in _ABANDONED
        token_total: int | None = 0
        estimate_total: float | None = 0.0
        for metric in metrics.values():
            if not isinstance(metric, Mapping):
                return CostObservation(cost_usd=None, tokens=None, observed_at=now)
            reported_usage = metric.get("accumulated_token_usage")
            usage: TokenUsage | None = None
            if (
                isinstance(reported_usage, Mapping)
                and reported_usage.get("prompt_tokens") is not None
                and reported_usage.get("completion_tokens") is not None
            ):
                try:
                    usage = TokenUsage.model_validate(reported_usage, strict=True)
                except ValueError:
                    usage = None
            metric_tokens = None if usage is None else usage.prompt_tokens + usage.completion_tokens
            try:
                responses = _NATIVE_RESPONSES.validate_python(
                    metric.get("response_latencies"), strict=True
                )
            except ValueError:
                responses = None
            if completed:
                try:
                    usages = _NATIVE_TOKEN_USAGES.validate_python(
                        metric.get("token_usages"), strict=True
                    )
                except ValueError:
                    metric_tokens = None
                else:
                    if (
                        responses is None
                        or any(not response.response_id for response in responses)
                        or any(
                            not item.response_id
                            or not {"prompt_tokens", "completion_tokens"} <= item.model_fields_set
                            for item in usages
                        )
                        or Counter(response.response_id for response in responses)
                        != Counter(item.response_id for item in usages)
                        or usage is None
                        or usage.prompt_tokens != sum(item.prompt_tokens for item in usages)
                        or usage.completion_tokens != sum(item.completion_tokens for item in usages)
                    ):
                        metric_tokens = None
            if token_total is not None:
                token_total = None if metric_tokens is None else token_total + metric_tokens
            if estimate_total is not None:
                try:
                    reported_cost = _NATIVE_COST_ESTIMATE.validate_python(
                        metric.get("accumulated_cost")
                    )
                    costs = _NATIVE_COSTS.validate_python(metric.get("costs"), strict=True)
                    priced_cost = _NATIVE_COST_ESTIMATE.validate_python(
                        sum(_NATIVE_COST_ESTIMATE.validate_python(cost.cost) for cost in costs)
                    )
                    if (
                        responses is None
                        or any(not response.response_id for response in responses)
                        or len(costs) != len(responses)
                        or priced_cost != reported_cost
                    ):
                        estimate_total = None
                    else:
                        estimate_total = _NATIVE_COST_ESTIMATE.validate_python(
                            estimate_total + priced_cost
                        )
                except ValueError:
                    estimate_total = None
        receipts_complete = (
            (
                _status(info) == ConversationExecutionStatus.FINISHED.value
                and token_total is not None
            )
            if completed
            else None
        )
        return CostObservation(
            cost_usd=None if receipts_complete is False else estimate_total,
            tokens=token_total,
            observed_at=now,
            native_receipts_complete=receipts_complete,
        )
    try:
        combined = ConversationStats.model_validate(stats).get_combined_metrics()
    except ValueError:
        return CostObservation(cost_usd=None, tokens=None, observed_at=now)
    cost_known = True
    tokens_known = True
    for metric in metrics.values():
        if not isinstance(metric, Mapping):
            return CostObservation(cost_usd=None, tokens=None, observed_at=now)
        cost_known = cost_known and metric.get("accumulated_cost") is not None
        reported_usage = metric.get("accumulated_token_usage")
        tokens_known = (
            tokens_known
            and isinstance(reported_usage, Mapping)
            and reported_usage.get("prompt_tokens") is not None
            and reported_usage.get("completion_tokens") is not None
        )
    usage = combined.accumulated_token_usage
    tokens = (
        None if not tokens_known or usage is None else usage.prompt_tokens + usage.completion_tokens
    )
    return CostObservation(
        cost_usd=combined.accumulated_cost if cost_known else None, tokens=tokens, observed_at=now
    )


def _status(info: Mapping[str, object]) -> str | None:
    status = info.get("execution_status")
    return status if isinstance(status, str) else None


class OpenHandsSession:
    """One OpenHands run in its own container; use it as a context manager.

    `__exit__` removes the container if `run` has not, so no path leaves it
    running unnoticed; `cleanup` then says whether removal was confirmed.
    """

    def __init__(
        self,
        config: OpenHandsAgentConfig,
        *,
        ara_path: Path,
        run_directory: Path,
        staging: Path,
        cancel: threading.Event,
        forbidden: tuple[str, ...],
        execution_started_at: float | None = None,
        execution_deadline: float | None = None,
    ) -> None:
        self._config = config
        self._execution_started_at = execution_started_at
        self._execution_deadline = execution_deadline
        self._transport = _DeadlineTransport(
            execution_deadline if execution_deadline is not None else float("inf"),
        )
        self._constructing: RemoteConversation | None = None
        self._rpc_failures: list[str] = []
        self._ara_path = ara_path
        self._run_directory = run_directory
        self._staging = staging
        self._cancel = cancel
        self._server_key = secrets.token_urlsafe(32)
        self._forbidden = (*forbidden, self._server_key)
        self._container_name = f"dissclaimer-agent-{secrets.token_hex(16)}"
        self._container_id: str | None = None
        self._cleanup: CleanupState = "not_started"
        self._run_triggered = False
        self._ended_in_error = False
        self._event_log: EventLogRecord | None = None
        self._confirmation_policy: Literal["never_confirm"] | None = None

    def _call(
        self,
        operation: Callable[[], _T],
        *,
        deadline: float,
        conversation: RemoteConversation | None = None,
        remove_on_timeout: bool = True,
    ) -> _T:
        """Bound an entire native operation, including all requests and SDK readiness waits."""

        _docker.execution_timeout(deadline=deadline, now=time.monotonic(), limit=600.0)
        cancelled = threading.Event()
        done = threading.Event()
        result: list[_T] = []
        errors: list[BaseException] = []

        def invoke() -> None:
            self._transport.scope.deadline = deadline
            self._transport.scope.cancelled = cancelled
            try:
                _docker.execution_timeout(deadline=deadline, now=time.monotonic(), limit=600.0)
                result.append(operation())
            except BaseException as error:
                errors.append(error)
            finally:
                if cancelled.is_set() and conversation is not None:
                    _disable_callbacks(conversation)
                done.set()

        threading.Thread(target=invoke, name="openhands-native", daemon=True).start()
        if not done.wait(timeout=max(0.0, deadline - time.monotonic())):
            cancelled.set()
            if conversation is not None:
                _disable_callbacks(conversation)
            # Cleanup has its own bounded allowance. Removing the authenticated,
            # nonce-owned server breaks blocked HTTP/WS I/O; cancelled request
            # scopes cannot issue later requests even if an SDK wait returns late.
            if remove_on_timeout:
                self._teardown()
            raise TimeoutError("the native operation exceeded its absolute allowance")
        if errors:
            raise errors[0]
        _docker.execution_timeout(deadline=deadline, now=time.monotonic(), limit=1.0)
        return result[0]

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._teardown()

    @property
    def cleanup(self) -> CleanupState:
        """Whether the container is confirmed removed, never started, or may remain."""

        return self._cleanup

    @property
    def known_credentials(self) -> tuple[str, ...]:
        """Credentials known to this session, held only in memory for evidence screening."""

        return self._forbidden

    def _record(
        self, phase: Literal["starting", "running", "removed", "unresolved"], detail: str = ""
    ) -> None:
        write_workspace(
            self._run_directory,
            WorkspaceRecord(
                phase=phase,
                container_id=self._container_id,
                image=self._config.runtime.server_image,
                detail=detail,
                event_log=self._event_log,
                confirmation_policy=self._confirmation_policy,
                container_name=self._container_name,
            ),
        )

    def _started(self, container_id: str) -> None:
        if not _docker.is_container_id(container_id):
            raise RuntimeError("docker printed an unexpected container ID")
        self._container_id = container_id
        self._cleanup = "unresolved"
        if self._transport._closed:
            self._teardown()
        else:
            self._record("running")

    def _launch_state(self, container_id: str | None, uncertain: bool) -> None:
        if container_id is not None:
            self._started(container_id)
            return
        self._cleanup = "unresolved" if uncertain else "not_started"
        self._record(
            "starting", "container creation not confirmed" if uncertain else "container not started"
        )

    def _teardown(self) -> None:
        self._transport._closed = True
        if self._constructing is not None:
            _disable_callbacks(self._constructing)
        if self._cleanup == "removed":
            return
        container_id = self._container_id
        if container_id is None:
            if self._cleanup != "unresolved":
                return
            discovered, known = _docker.find_container(self._container_name)
            if not known:
                self._record("unresolved", "container creation could not be reconciled")
                return
            if discovered is None:
                self._cleanup = "not_started"
                self._record("removed", "no container exists under the generated launch name")
                return
            container_id = discovered
            self._container_id = container_id
            self._cleanup = "unresolved"
        if _docker.remove(
            container_id, confirm_seconds=self._config.runtime.removal_confirm_seconds
        ):
            self._cleanup = "removed"
            self._record("removed")
        else:
            self._cleanup = "unresolved"
            self._record("unresolved", "removal could not be confirmed")

    def _close(self, conversation: RemoteConversation) -> None:
        """Stop callbacks explicitly: the SDK's close otherwise suppresses stop errors."""

        _disable_callbacks(conversation)
        client = getattr(conversation, "_ws_client", None)
        if client is not None:
            client.stop()
        conversation.close()

    def _start_workspace(self, deadline: float) -> DockerWorkspace:
        runtime = self._config.runtime
        return _OwnedDockerWorkspace(
            server_image=runtime.server_image,
            platform=runtime.platform,
            enable_gpu=runtime.enable_gpu,
            gpu_devices=runtime.gpu_devices,
            network=runtime.network,
            volumes=[
                f"{self._ara_path}:{ARA_MOUNT}:ro",
                *cache_volumes(
                    runtime.cache_mounts, protected=(self._ara_path, self._run_directory)
                ),
            ],
            fixed_environment={
                mount.env_var: mount.container_path
                for mount in runtime.cache_mounts
                if mount.env_var is not None
            },
            forward_env=[],
            detach_logs=False,
            health_check_timeout=runtime.health_check_timeout_seconds,
            launch_timeout=runtime.launch_timeout_seconds,
            request_timeout=runtime.server_request_timeout_seconds,
            shm_size_mb=runtime.shm_size_mb,
            tmpfs_size_mb=runtime.tmpfs_size_mb,
            container_name=self._container_name,
            cidfile=self._staging / "container.cid",
            launch_state=self._launch_state,
            api_key=self._server_key,
            execution_deadline=deadline,
            transport=self._transport,
        )

    def _create_conversation(
        self, workspace: DockerWorkspace, deadline: float, llm: LLM
    ) -> RemoteConversation:
        runtime = self._config.runtime
        assert self._container_id is not None
        _docker.create_directory(
            self._container_id,
            SUPPORT_PATH,
            execution_deadline=deadline,
        )
        if runtime.enable_terminal:
            agent = get_default_agent(llm, cli_mode=not runtime.enable_browser)
        else:
            agent = Agent(
                llm=llm,
                tools=[Tool(name=FileEditorTool.name)],
                include_default_tools=[FinishTool.__name__],
                system_prompt_kwargs={"cli_mode": True},
            )
        if self._config.credential_safety.billing_mode == "subscription":
            # A hidden summarizer can recover from requests without usage receipts.
            agent = agent.model_copy(update={"condenser": None})
        conversation = RemoteConversation.__new__(RemoteConversation)
        self._constructing = conversation
        self._call(
            lambda: RemoteConversation.__init__(
                conversation,
                agent=agent,
                workspace=workspace,
                max_iteration_per_run=self._config.budget.max_iterations,
                visualizer=None,
                delete_on_close=False,
            ),
            deadline=deadline,
            conversation=conversation,
        )
        self._constructing = None
        return conversation

    def _configure_confirmation(self, conversation: RemoteConversation, deadline: float) -> None:
        self._call(
            lambda: conversation.set_confirmation_policy(NeverConfirm()),
            deadline=deadline,
            conversation=conversation,
        )
        info = self._call(
            conversation.state.refresh_from_server,
            deadline=deadline,
            conversation=conversation,
        )
        policy = ConfirmationPolicyBase.model_validate(info.get("confirmation_policy"))
        if not isinstance(policy, NeverConfirm):
            raise RuntimeError("the fresh remote conversation policy is not NeverConfirm")
        self._confirmation_policy = "never_confirm"
        self._record("running")

    def _trigger(self, conversation: RemoteConversation, message: str, deadline: float) -> None:
        self._call(
            lambda: conversation.send_message(message),  # type: ignore[misc, arg-type]
            deadline=deadline,
            conversation=conversation,
        )

        def trigger() -> None:
            _docker.execution_timeout(deadline=deadline, now=time.monotonic(), limit=1.0)
            self._run_triggered = True
            conversation.run(blocking=False)  # type: ignore[misc, arg-type]

        self._call(trigger, deadline=deadline, conversation=conversation)

    def _poll(
        self,
        conversation: RemoteConversation,
        *,
        deadline: float,
    ) -> tuple[str | None, CostObservation | None]:
        try:
            info = self._call(
                conversation.state.refresh_from_server,
                deadline=deadline,
                conversation=conversation,
            )
        except OSError:
            raise
        except Exception as error:
            self._rpc_failures.append(f"poll failed ({type(error).__name__})")
            return None, None
        status = _status(info)
        if status in _TERMINAL or status in _ABANDONED:
            self._ended_in_error = status == ConversationExecutionStatus.ERROR.value
        return status, _observation(
            info, time.monotonic(), billing_mode=self._config.credential_safety.billing_mode
        )

    def _terminal_kind(self, status: str) -> StopKind:
        """`finished`, or `conversation_failed` until the event collection refines an error."""

        if status == ConversationExecutionStatus.FINISHED.value:
            return "finished"
        self._ended_in_error = status == ConversationExecutionStatus.ERROR.value
        return "conversation_failed"

    def _snapshot(self, events: list[Any]) -> _Snapshot:
        """Serialize, screen, and cut one snapshot; note its last conversation-error code."""

        error_code: str | None = None
        for event in reversed(events):
            if isinstance(event, ConversationErrorEvent):
                error_code = event.code
                break
        prepared = prepare_event_log(
            (event.model_dump_json(exclude_none=True).encode("utf-8") for event in events),
            max_bytes=self._config.output_limits.max_event_log_bytes,
            forbidden=self._forbidden,
        )
        # This session sends one user message and configures no critic. Further
        # native user messages signal recovery without a ledger of every attempted call.
        native_recovery = (
            sum(isinstance(event, MessageEvent) and event.source == "user" for event in events) > 1
        )
        return _Snapshot(prepared=prepared, error_code=error_code, native_recovery=native_recovery)

    def _collected_stop(
        self,
        stop: SessionStop,
        final: CostObservation | None,
        selection: _Selection | None,
    ) -> tuple[SessionStop, CostObservation | None]:
        if (
            selection is not None
            and selection.native_recovery
            and self._config.credential_safety.billing_mode == "subscription"
        ):
            stop = stop.model_copy(
                update={
                    "kind": "accounting_failed" if stop.kind == "finished" else stop.kind,
                    "accounting": "unresolved",
                    "detail": f"{stop.detail}; native recovery has no complete attempted-call ledger",
                }
            )
            if final is not None:
                final = final.model_copy(
                    update={"cost_usd": None, "native_receipts_complete": False}
                )
        if selection is not None and selection.snapshot is not None and self._ended_in_error:
            error_code = selection.snapshot.error_code
            if error_code in _PROVIDER_REJECTION_CODES:
                stop = stop.model_copy(
                    update={
                        "kind": "provider_rejected",
                        "detail": f"{stop.detail}; the provider rejected the request ({error_code})",
                    }
                )
            elif (
                stop.kind in {"conversation_failed", "accounting_failed"}
                and error_code == _MAX_ITERATIONS_CODE
            ):
                stop = stop.model_copy(update={"kind": "iterations_exhausted"})
        return stop, final

    def _collect(self, conversation: RemoteConversation) -> _Selection:
        """Collect the events on a daemon thread; take what is prepared by the deadline.

        The collector prepares the cached events, offers them, reconciles the
        cache with the server, and prepares and offers the result. It never
        writes a file. The session waits at most `_COLLECT_SECONDS` and then
        reads only the handoff; an unfinished collector is abandoned, not
        cancelled, and its late results are ignored.
        """

        collection = _Collection()
        deadline = time.monotonic() + _COLLECT_SECONDS

        def collect() -> None:
            try:
                try:
                    events = conversation.state.events
                    cached = self._snapshot(events[:])
                except Exception as error:
                    collection.offer(_failed_snapshot(error), "cached")
                    return
                collection.offer(cached, "cached")
                del cached
                collection.refreshing()
                try:
                    self._call(
                        events.reconcile,
                        deadline=deadline,
                        conversation=conversation,
                        remove_on_timeout=False,
                    )
                except Exception as error:
                    self._rpc_failures.append(f"event refresh failed ({type(error).__name__})")
                    collection.refreshed("failed")
                    return
                collection.refreshed("returned")
                try:
                    replacement = self._snapshot(events[:])
                except Exception as error:
                    replacement = _failed_snapshot(error)
                collection.offer(replacement, "after_refresh")
            finally:
                collection.done.set()

        threading.Thread(target=collect, name="openhands-events", daemon=True).start()
        collection.done.wait(timeout=max(0.0, deadline - time.monotonic()))
        return collection.select()

    def _stage(self, selection: _Selection) -> EventLogRecord:
        """Write the selected snapshot to the staging directory and return its record."""

        snapshot = selection.snapshot
        if selection.source is None or snapshot is None:
            reasons = (snapshot.prepared.detail if snapshot is not None else "", selection.detail)
            return unavailable_record(
                selection.refresh, "; ".join(reason for reason in reasons if reason)
            )
        return write_event_log(
            snapshot.prepared,
            self._staging / EVENT_LOG_NAME,
            refresh=selection.refresh,
            source=selection.source,
            detail=selection.detail,
        )

    def _control(
        self,
        conversation: RemoteConversation,
        *,
        started_at: float,
        deadline: float,
    ) -> tuple[SessionStop, CostObservation | None]:
        """Run until a terminal status or a policy stop; settle; return the stop and final cost."""

        budget = self._config.budget
        latest: CostObservation | None = None
        previous: CostObservation | None = None
        while True:
            stale_deadline = (
                started_at if latest is None else latest.observed_at
            ) + budget.max_accounting_staleness_seconds
            poll_deadline = min(deadline, stale_deadline)
            wait_seconds = min(
                budget.poll_interval_seconds, max(0.0, poll_deadline - time.monotonic())
            )
            cancel_requested = self._cancel.wait(timeout=wait_seconds)
            if time.monotonic() >= deadline:
                return self._settled(
                    conversation,
                    "wall_timeout",
                    "the absolute execution deadline was reached",
                    latest,
                    already_stopped=False,
                )
            status, observed = self._poll(conversation, deadline=poll_deadline)
            if observed is not None:
                previous, latest = latest, observed
            policy_latest = latest
            if observed is None and self._config.credential_safety.billing_mode == "subscription":
                policy_latest = None
            decision = decide(
                budget,
                now=time.monotonic(),
                started_at=started_at,
                latest=policy_latest,
                previous=previous,
                cancel_requested=cancel_requested,
                billing_mode=self._config.credential_safety.billing_mode,
            )
            if decision.accounting == "unresolved":
                break
            if status in _TERMINAL:
                kind = self._terminal_kind(status)
                return self._settled(
                    conversation,
                    kind,
                    f"the conversation ended: {status}",
                    latest,
                    already_stopped=True,
                )
            if status in _ABANDONED:
                return self._settled(
                    conversation,
                    "conversation_failed",
                    f"the conversation stopped unexpectedly: {status}",
                    latest,
                    already_stopped=True,
                )
            if decision.cause is not None:
                return self._settled(
                    conversation,
                    _STOP_KINDS[decision.cause],
                    decision.detail,
                    latest,
                    already_stopped=False,
                )
        self._interrupt(conversation, time.monotonic() + _SETTLE_SECONDS)
        return (
            SessionStop(kind="accounting_failed", accounting="unresolved", detail=decision.detail),
            latest,
        )

    def _interrupt(self, conversation: RemoteConversation, deadline: float) -> bool:
        """Ask the server to cancel the agent's current step; wait for the answer until `deadline`.

        `/interrupt` cancels an in-flight step, where `/pause` waits for it to
        finish. Its HTTP timeout is limited to the remaining settlement grace.
        The request runs on its own thread so that no stop waits past
        `deadline`; `docker pause` freezes the container afterwards anyway.
        """

        if self._transport._closed:
            return False
        try:
            self._call(conversation.interrupt, deadline=deadline, conversation=conversation)
        except OSError:
            raise
        except Exception as error:
            self._rpc_failures.append(f"interrupt failed ({type(error).__name__})")
            return False
        return True

    def _settled(
        self,
        conversation: RemoteConversation,
        kind: StopKind,
        detail: str,
        latest: CostObservation | None,
        *,
        already_stopped: bool,
    ) -> tuple[SessionStop, CostObservation | None]:
        """Stop remote work if needed and read the final cost once it can no longer grow."""

        deadline = time.monotonic() + _SETTLE_SECONDS
        subscription = self._config.credential_safety.billing_mode == "subscription"
        interrupt_confirmed = already_stopped or self._interrupt(conversation, deadline)
        if subscription and latest is not None:
            problem = accounting_problem(latest, None, billing_mode="subscription")
            if problem is not None:
                return SessionStop(
                    kind=kind, accounting="unresolved", detail=f"{detail}; {problem}"
                ), latest
        while True:
            if self._transport._closed:
                return (
                    SessionStop(
                        kind=kind,
                        accounting="unresolved",
                        detail=f"{detail}; runtime stopped before final accounting was confirmed",
                    ),
                    latest,
                )
            status, observed = self._poll(conversation, deadline=deadline)
            if subscription and observed is not None:
                problem = accounting_problem(observed, latest, billing_mode="subscription")
                latest = observed
                if problem is not None:
                    return SessionStop(
                        kind=kind, accounting="unresolved", detail=f"{detail}; {problem}"
                    ), observed
            if (
                observed is not None
                and status is not None
                and (already_stopped or status != ConversationExecutionStatus.RUNNING.value)
                and (not subscription or status in _TERMINAL or status in _ABANDONED)
            ):
                if subscription:
                    if not interrupt_confirmed:
                        return SessionStop(
                            kind=kind,
                            accounting="unresolved",
                            detail=f"{detail}; the interrupt was not confirmed",
                        ), observed
                    accounting: AccountingState = "subscription"
                else:
                    problem = accounting_problem(observed, latest)
                    if problem is not None:
                        return SessionStop(
                            kind=kind, accounting="unresolved", detail=f"{detail}; {problem}"
                        ), observed
                    accounting = "measured"
                return SessionStop(kind=kind, accounting=accounting, detail=detail), observed
            if time.monotonic() >= deadline:
                return (
                    SessionStop(
                        kind=kind,
                        accounting="unresolved",
                        detail=f"{detail}; remote work did not stop within {_SETTLE_SECONDS:.0f}s",
                    ),
                    latest,
                )
            time.sleep(
                min(
                    self._config.budget.poll_interval_seconds, max(0.0, deadline - time.monotonic())
                )
            )

    def _copy(
        self,
        source: str,
        destination: Path,
        limit: int,
        *,
        deadline: float,
    ) -> tuple[Path | None, str]:
        assert self._container_id is not None
        try:
            copied = _docker.copy_out(
                self._container_id,
                source,
                destination,
                limit,
                retrieval_deadline=deadline,
            )
        except _docker.CopyTooLarge:
            destination.unlink(missing_ok=True)
            return None, f"{source} exceeds {limit} bytes as an archive"
        except (TimeoutError, subprocess.TimeoutExpired):
            destination.unlink(missing_ok=True)
            return None, f"{source} could not be copied within the retrieval allowance"
        except (OSError, _docker.DockerUnavailable) as error:
            destination.unlink(missing_ok=True)
            return None, f"{source} could not be copied ({type(error).__name__})"
        if not copied:
            destination.unlink(missing_ok=True)
            return None, f"Docker could not retrieve {source}"
        return destination, ""

    def _retrieve(self) -> tuple[Path | None, str, Path | None, str]:
        """Freeze the container, then copy the fixed draft and support paths out of it."""

        assert self._container_id is not None
        deadline = time.monotonic() + _RETRIEVE_SECONDS
        if self._cleanup == "removed":
            problem = "the server was removed to bound an unresponsive native operation"
            return None, problem, None, problem
        if not _docker.freeze(self._container_id, retrieval_deadline=deadline):
            problem = "the container could not be frozen, so nothing was retrieved from it"
            return None, problem, None, problem
        limits = self._config.output_limits
        draft, draft_problem = self._copy(
            DRAFT_PATH,
            self._staging / "draft.tar",
            limits.max_report_bytes + _ARCHIVE_OVERHEAD_BYTES,
            deadline=deadline,
        )
        support, support_problem = self._copy(
            SUPPORT_PATH,
            self._staging / "support.tar",
            limits.max_archive_bytes,
            deadline=deadline,
        )
        return draft, draft_problem, support, support_problem

    def run(self, message: str) -> SessionOutcome:
        """Run the task `message` to a stop, retrieve its files, and remove the container.

        Raise `OSError` when the event file cannot be staged or a workspace
        record cannot be written; the container is still removed and the
        conversation closed. A close failure is propagated after container removal is attempted.
        """

        entered = time.monotonic()
        started = entered if self._execution_started_at is None else self._execution_started_at
        deadline = min(entered, started) + self._config.budget.max_wall_seconds
        if self._execution_deadline is not None:
            deadline = min(deadline, self._execution_deadline)
        self._transport.deadline = deadline
        require_provider(
            self._config.llm.env_prefix,
            os.environ,
            credential_safety=self._config.credential_safety,
        )
        llm = LLM.load_from_env(prefix=self._config.llm.env_prefix)
        subscription = self._config.credential_safety.billing_mode == "subscription"
        if self._config.llm.capability_overrides or (subscription and llm.num_retries > 1):
            settings = llm.model_dump()
            if self._config.llm.capability_overrides:
                settings["capability_overrides"] = self._config.llm.capability_overrides
            if subscription:
                # SDK retries have no durable attempted-inference receipt ledger.
                settings["num_retries"] = min(llm.num_retries, 1)
            llm = LLM.model_validate(settings)
        require_subscription_endpoint(self._config.credential_safety, llm.base_url)
        accounting: AccountingState = (
            "subscription"
            if self._config.credential_safety.billing_mode == "subscription"
            else "measured"
        )
        self._record("starting")
        try:
            workspace = self._call(lambda: self._start_workspace(deadline), deadline=deadline)
        except Exception as error:
            expired = time.monotonic() >= deadline
            self._teardown()
            self._transport.close()
            detail = f"the workspace did not start ({type(error).__name__})"
            if expired and self._container_id is None and self._cleanup == "not_started":
                detail = (
                    "the absolute execution allowance was exhausted; the container never started"
                )
                self._record("removed", detail)
            return SessionOutcome(
                stop=SessionStop(
                    kind="wall_timeout" if expired else "workspace_start_failed",
                    accounting=accounting,
                    detail=detail,
                ),
                cost_usd=0.0 if accounting == "measured" else None,
                tokens=0,
                wall_seconds=time.monotonic() - started,
                draft_archive=None,
                draft_problem="",
                support_archive=None,
                support_problem="",
                cleanup=self._cleanup,
                container_id=self._container_id,
                event_log=None,
            )
        final: CostObservation | None = None
        conversation: RemoteConversation | None = None
        try:
            try:
                conversation = self._call(
                    lambda: self._create_conversation(workspace, deadline, llm),
                    deadline=deadline,
                )
                self._configure_confirmation(conversation, deadline)
                # Startup spends wall time, but provider accounting begins only with run().
                accounting_started_at = time.monotonic()
                self._trigger(conversation, message, deadline)
                stop, final = self._control(
                    conversation, started_at=accounting_started_at, deadline=deadline
                )
            except Exception as error:
                expired = time.monotonic() >= deadline
                if conversation is not None:
                    self._interrupt(conversation, time.monotonic() + _SETTLE_SECONDS)
                self._ended_in_error = False
                stop = SessionStop(
                    kind="wall_timeout" if expired else "conversation_failed",
                    accounting="unresolved" if self._run_triggered else accounting,
                    detail=f"the conversation failed ({type(error).__name__})",
                )
            selection = None if conversation is None else self._collect(conversation)
            stop, final = self._collected_stop(stop, final, selection)
            if conversation is not None:
                self._close(conversation)
                conversation = None
            draft, draft_problem, support, support_problem = self._retrieve()
            if selection is not None:
                self._event_log = self._stage(selection)
                self._record("removed" if self._cleanup == "removed" else "running")
        finally:
            try:
                if conversation is not None:
                    self._close(conversation)
            finally:
                self._teardown()
                self._transport.close()
        cost: float | None = None
        tokens: int | None = None if final is None else final.tokens
        estimate: float | None = None
        if not self._run_triggered and stop.accounting != "unresolved":
            tokens = 0
            cost = 0.0 if stop.accounting == "measured" else None
        elif final is not None:
            if stop.accounting == "measured":
                cost = final.cost_usd
            if self._config.credential_safety.billing_mode == "subscription":
                native_cost = final.cost_usd
                if native_cost is not None:
                    try:
                        estimate = _NATIVE_COST_ESTIMATE.validate_python(native_cost)
                    except ValueError:
                        estimate = None
        if self._rpc_failures:
            stop = stop.model_copy(update={"detail": "; ".join((stop.detail, *self._rpc_failures))})
        return SessionOutcome(
            stop=stop,
            cost_usd=cost,
            native_cost_estimate_usd=estimate,
            tokens=tokens,
            wall_seconds=time.monotonic() - started,
            draft_archive=draft,
            draft_problem=draft_problem,
            support_archive=support,
            support_problem=support_problem,
            cleanup=self._cleanup,
            container_id=self._container_id,
            event_log=self._event_log,
        )


def provider_secret(env_prefix: str) -> str | None:
    """The API key the model will be given, so host output can be checked for it."""

    value = os.environ.get(f"{env_prefix}API_KEY")
    return value if value else None
