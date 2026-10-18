"""The OpenHands experiment agent and general structured-task execution API.

`create_agent(config)` validates a configuration mapping into an
`OpenHandsAgentConfig` and returns an `OpenHandsAgent`. The agent runs each
request in a fresh Docker container from a pinned OpenHands agent-server
image, with the ARA mounted read-only; the model may write and run its own
runner code there. The host validates the model's draft report and
publishes the terminal report, its supporting files, and the host-only
`usage.json` and `workspace.json` beside it, and exports the conversation's
events to `openhands-events.jsonl` in the support directory, recorded in
`workspace.json` as an `EventLogRecord`. `recover_workspace` removes a
container that an interrupted run left behind.

`run_structured_task(request, config)` executes a `StructuredTaskRequest`
without an experiment or registered family. It publishes a `StructuredTaskResult`
containing the validated response, safe raw evidence, support commitments,
events and usage. Its limits and unresolved-run policy are the same as the
experiment agent's.

`run_bounded_response(request, receipt_directory=...)` owns one stateless native
Responses request with only caller-supplied tools and no tool execution. Its durable
journal prevents redispatch after completion or uncertain interruption.

Importing this package does not import OpenHands; a run does.
"""

from importlib import import_module
from typing import TYPE_CHECKING

from dissclaimer.agents.openhands._agent import (
    OpenHandsAgent,
    OpenHandsAgentError,
    OperationalFailure,
    RequestRejected,
)
from dissclaimer.agents.openhands._budget import (
    AccountingState,
    BudgetDecision,
    CostObservation,
    StopCause,
    accounting_problem,
    decide,
)
from dissclaimer.agents.openhands._config import (
    BillingMode,
    BudgetConfig,
    CacheMount,
    CredentialSafety,
    LlmConfig,
    OpenHandsAgentConfig,
    OutputLimits,
    PlatformName,
    RuntimeConfig,
    SubscriptionCredentialSafety,
)
from dissclaimer.agents.openhands._events import (
    EVENT_LOG_NAME,
    EventLogRecord,
    EventLogRefresh,
    EventLogSource,
    EventLogStatus,
)
from dissclaimer.agents.openhands._factory import create_agent
from dissclaimer.agents.openhands._finalize import (
    RequestSchemaInvalid,
    SessionStop,
    StopKind,
    SupportRejected,
    SupportVerified,
    finalize,
    report_validator,
)
from dissclaimer.agents.openhands._provider import AgentConfigError
from dissclaimer.agents.openhands._state import (
    USAGE_FILE,
    WORKSPACE_FILE,
    UsageAccounting,
    UsageRecord,
    WorkspaceRecord,
    read_workspace,
    recover_workspace,
    usage_record,
)
from dissclaimer.agents.openhands._support import (
    ArchiveLimits,
    ArchiveRejected,
    ExtractedFile,
    extract_archive,
    read_single_file,
)

if TYPE_CHECKING:
    from dissclaimer.agents.openhands._bounded import (
        BoundedCompletion,
        BoundedResponseRequest,
        BoundedResponseResult,
        BoundedResponseStatus,
        BoundedResponseUsage,
        BoundedToolDefinition,
        run_bounded_response,
    )
    from dissclaimer.agents.openhands._structured import (
        StructuredOutput,
        StructuredTaskRequest,
        StructuredTaskResult,
        run_structured_task,
        validate_structured_input,
        validate_structured_output,
    )


def __getattr__(name: str) -> object:
    if name in {
        "BoundedCompletion",
        "BoundedResponseRequest",
        "BoundedResponseResult",
        "BoundedResponseStatus",
        "BoundedResponseUsage",
        "BoundedToolDefinition",
        "run_bounded_response",
    }:
        return getattr(import_module("dissclaimer.agents.openhands._bounded"), name)
    if name in {
        "StructuredOutput",
        "StructuredTaskRequest",
        "StructuredTaskResult",
        "run_structured_task",
        "validate_structured_input",
        "validate_structured_output",
    }:
        return getattr(import_module("dissclaimer.agents.openhands._structured"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "EVENT_LOG_NAME",
    "USAGE_FILE",
    "WORKSPACE_FILE",
    "AccountingState",
    "AgentConfigError",
    "ArchiveLimits",
    "ArchiveRejected",
    "BillingMode",
    "BoundedCompletion",
    "BoundedResponseRequest",
    "BoundedResponseResult",
    "BoundedResponseStatus",
    "BoundedResponseUsage",
    "BoundedToolDefinition",
    "BudgetConfig",
    "BudgetDecision",
    "CacheMount",
    "CostObservation",
    "CredentialSafety",
    "EventLogRecord",
    "EventLogRefresh",
    "EventLogSource",
    "EventLogStatus",
    "ExtractedFile",
    "LlmConfig",
    "OpenHandsAgent",
    "OpenHandsAgentConfig",
    "OpenHandsAgentError",
    "OperationalFailure",
    "OutputLimits",
    "PlatformName",
    "RequestRejected",
    "RequestSchemaInvalid",
    "RuntimeConfig",
    "SessionStop",
    "StopCause",
    "StopKind",
    "StructuredOutput",
    "StructuredTaskRequest",
    "StructuredTaskResult",
    "SubscriptionCredentialSafety",
    "SupportRejected",
    "SupportVerified",
    "UsageAccounting",
    "UsageRecord",
    "WorkspaceRecord",
    "accounting_problem",
    "create_agent",
    "decide",
    "extract_archive",
    "finalize",
    "read_single_file",
    "read_workspace",
    "recover_workspace",
    "report_validator",
    "run_bounded_response",
    "run_structured_task",
    "usage_record",
    "validate_structured_input",
    "validate_structured_output",
]
