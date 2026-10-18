"""The experiment-agent boundary: its schemas, the agent Protocol and generator, and the reader.

An `ExperimentFamily` describes a kind of experiment to an agent; a claim's
`FamilyBinding` selects one and supplies its parameters; `experiment_request`
validates the binding and builds the `ExperimentRequest`; the agent writes an
`ExperimentReport`, which `load_cases` turns into a typed `CaseBatch` or a
`GenerationStopped` error. Installed families register under the
`aratest.families` entry-point group and are found through `FamilyRegistry`.

An `ExperimentAgent` runs a request and publishes the report, for example
with `write_report_atomically`; `AgentGenerator` wraps one agent and one
request as a `Generator`, runs the agent once, and reads the report back.
`ScriptedAgent` publishes a report its caller already holds. Installed agents
register an `AgentFactory` under the `AGENTS_GROUP` (`aratest.agents`)
entry-point group; `AgentRegistry` finds one by name.

`aratest.records` may import this package; this package never imports
`aratest.records`.
"""

from aratest.claims import FamilyBinding
from aratest.experiments._agent import (
    ExperimentAgent,
    OutputPathOccupied,
    OutputPathRejected,
    require_fresh_output,
    write_report_atomically,
)
from aratest.experiments._agent_generator import (
    AgentContractError,
    AgentGenerator,
    AgentRunError,
    GenerationAlreadyAttempted,
    RequestSchemaMismatch,
)
from aratest.experiments._agents import (
    AGENTS_GROUP,
    AgentFactory,
    AgentRegistry,
    UnknownAgent,
)
from aratest.experiments._families import (
    FAMILY_ENTRY_POINT_GROUP,
    DuplicateFamily,
    FamilyRegistry,
    FamilyVersionMismatch,
    UnknownFamily,
)
from aratest.experiments._report import (
    GenerationOutcome,
    GenerationStopped,
    ReportMalformed,
    ReportMissing,
    ReportSchemaMismatch,
    ResultFileError,
    load_cases,
    read_report,
)
from aratest.experiments._request import (
    FamilyBindingMismatch,
    FamilyParamsInvalid,
    experiment_request,
    report_schema,
)
from aratest.experiments._schemas import (
    STATUS_RULES,
    ExperimentFamily,
    ExperimentReport,
    ExperimentRequest,
    FileRef,
    GenerationReason,
    GenerationReasonCode,
    GenerationStatus,
    JsonSchema,
    ReportFormatVersion,
    StatusRule,
)
from aratest.experiments._scripted import ScriptedAgent

__all__ = [
    "AGENTS_GROUP",
    "FAMILY_ENTRY_POINT_GROUP",
    "STATUS_RULES",
    "AgentContractError",
    "AgentFactory",
    "AgentGenerator",
    "AgentRegistry",
    "AgentRunError",
    "DuplicateFamily",
    "ExperimentAgent",
    "ExperimentFamily",
    "ExperimentReport",
    "ExperimentRequest",
    "FamilyBinding",
    "FamilyBindingMismatch",
    "FamilyParamsInvalid",
    "FamilyRegistry",
    "FamilyVersionMismatch",
    "FileRef",
    "GenerationAlreadyAttempted",
    "GenerationOutcome",
    "GenerationReason",
    "GenerationReasonCode",
    "GenerationStatus",
    "GenerationStopped",
    "JsonSchema",
    "OutputPathOccupied",
    "OutputPathRejected",
    "ReportFormatVersion",
    "ReportMalformed",
    "ReportMissing",
    "ReportSchemaMismatch",
    "RequestSchemaMismatch",
    "ResultFileError",
    "ScriptedAgent",
    "StatusRule",
    "UnknownAgent",
    "UnknownFamily",
    "experiment_request",
    "load_cases",
    "read_report",
    "report_schema",
    "require_fresh_output",
    "write_report_atomically",
]
