"""The data side of the agent boundary: families, requests, and terminal reports.

An experiment family describes a task to an agent; a request is one task; a
report is what the agent writes back. A report holds measurements and how
complete they are, never a verdict: checking the cases is `check`'s job.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final, Literal, Self, assert_never

from pydantic import AfterValidator, BaseModel, Field, JsonValue, StrictStr, model_validator

from aratest.claims import (
    CaseSchemaError,
    NoVerdict,
    NoVerdictReason,
    SavedCaseBatch,
    SchemaRef,
    schema_ref_of,
)

_HEX_DIGITS: Final[frozenset[str]] = frozenset("0123456789abcdef")
_SHA256_LENGTH: Final[int] = 64


def _require_nonblank(value: str) -> str:
    if value.strip() == "":
        raise ValueError("must not be blank")
    return value


def _require_sha256(value: str) -> str:
    if len(value) != _SHA256_LENGTH or not set(value) <= _HEX_DIGITS:
        raise ValueError("must be a SHA-256 digest: 64 lowercase hexadecimal digits")
    return value


def _require_contained_path(value: str) -> str:
    """`value` when it is a canonical relative POSIX path that stays beneath its base."""

    if value == "" or "\\" in value or "\x00" in value:
        raise ValueError(f"{value!r} is not a relative POSIX path")
    if value.startswith("/"):
        raise ValueError(f"{value!r} is absolute; give a path relative to the report")
    for part in value.split("/"):
        if part in ("", ".", ".."):
            raise ValueError(f"{value!r} is not canonical: it has an empty, '.', or '..' segment")
    return value


type Text = Annotated[StrictStr, AfterValidator(_require_nonblank)]
"""Nonblank text."""

type JsonSchema = dict[str, JsonValue]
"""A JSON Schema document as JSON data."""

GenerationStatus = Literal["complete", "incomplete", "failed", "declined"]
"""How generation ended. `complete` says generation finished, not that a claim holds."""

GenerationReasonCode = Literal[
    "not_admitted",
    "exceeds_compute",
    "environment_unbuildable",
    "baseline_not_reproduced",
    "budget_exhausted",
    "gave_up",
]
"""Why generation stopped short of a complete batch."""


def _no_verdict_reason(code: GenerationReasonCode) -> NoVerdictReason:
    match code:
        case "budget_exhausted":
            return "gave_up"
        case (
            "not_admitted"
            | "exceeds_compute"
            | "environment_unbuildable"
            | "baseline_not_reproduced"
            | "gave_up"
        ):
            return code
        case _:
            assert_never(code)


class GenerationReason(BaseModel, frozen=True, extra="forbid"):
    """A typed reason code, and prose for the researcher that decides nothing."""

    code: GenerationReasonCode
    detail: Text

    def as_no_verdict(self) -> NoVerdict:
        """The generation-stage `NoVerdict` this reason is shown as.

        Every code maps to the `NoVerdict` reason of the same name, except
        `budget_exhausted`, which is shown as `gave_up`.
        """

        return NoVerdict(reason=_no_verdict_reason(self.code), detail=self.detail)


class FileRef(BaseModel, frozen=True, extra="forbid"):
    """A supporting file for the researcher to inspect: a log, a diff, a plan.

    `path` is a canonical relative POSIX path beneath the report's directory.
    Supporting files are never replay inputs, and the reader does not open
    them; a viewer must resolve and contain the path again before reading it.
    """

    path: Annotated[StrictStr, AfterValidator(_require_contained_path)]
    description: str = ""
    sha256: Annotated[StrictStr, AfterValidator(_require_sha256)] | None = None


type Presence = Literal["required", "optional", "absent"]


class StatusRule(BaseModel, frozen=True, extra="forbid"):
    """What a report of one status must, may, and must not carry.

    `coverage_complete` is the batch's required `coverage.complete`, and
    `min_cases` the fewest cases it holds, when a batch is present.
    """

    reason: Literal["required", "absent"]
    reason_codes: frozenset[GenerationReasonCode]
    batch: Presence
    coverage_complete: bool
    min_cases: int


STATUS_RULES: Final[Mapping[GenerationStatus, StatusRule]] = MappingProxyType(
    {
        "complete": StatusRule(
            reason="absent",
            reason_codes=frozenset(),
            batch="required",
            coverage_complete=True,
            min_cases=0,
        ),
        "incomplete": StatusRule(
            reason="required",
            reason_codes=frozenset(
                {
                    "budget_exhausted",
                    "gave_up",
                    "environment_unbuildable",
                    "baseline_not_reproduced",
                }
            ),
            batch="required",
            coverage_complete=False,
            min_cases=1,
        ),
        "failed": StatusRule(
            reason="required",
            reason_codes=frozenset(
                {
                    "environment_unbuildable",
                    "baseline_not_reproduced",
                    "budget_exhausted",
                    "gave_up",
                }
            ),
            batch="optional",
            coverage_complete=False,
            min_cases=0,
        ),
        "declined": StatusRule(
            reason="required",
            reason_codes=frozenset({"not_admitted", "exceeds_compute"}),
            batch="absent",
            coverage_complete=False,
            min_cases=0,
        ),
    }
)
"""The status table every report obeys; the reader and `report_schema` both use it."""

ReportFormatVersion = Literal["1"]
"""The experiment report format versions this package reads."""


def check_status(
    status: GenerationStatus,
    reason: GenerationReason | None,
    batch: SavedCaseBatch | None,
) -> None:
    """Raise `ValueError` when `reason` and `batch` break `status`'s rule in `STATUS_RULES`."""

    rule = STATUS_RULES[status]
    if rule.reason == "absent" and reason is not None:
        raise ValueError(f"a {status} report gives no reason")
    if rule.reason == "required":
        if reason is None:
            raise ValueError(f"a {status} report must give a reason")
        if reason.code not in rule.reason_codes:
            allowed = ", ".join(sorted(rule.reason_codes))
            raise ValueError(
                f"a {status} report cannot give reason {reason.code!r}; allowed: {allowed}"
            )
    if batch is None:
        if rule.batch == "required":
            raise ValueError(f"a {status} report must hold a batch")
        return
    if rule.batch == "absent":
        raise ValueError(f"a {status} report holds no batch")
    if batch.coverage.complete != rule.coverage_complete:
        expected = "complete" if rule.coverage_complete else "incomplete"
        raise ValueError(f"a {status} report's batch coverage must be {expected}")
    if len(batch.cases) < rule.min_cases:
        raise ValueError(f"a {status} report's batch must hold at least {rule.min_cases} case")


class ExperimentReport(BaseModel, frozen=True, extra="forbid"):
    """The terminal report an experiment agent writes: measurements, never a verdict.

    `STATUS_RULES` decides which reasons and batches each status allows. A
    `complete` report holds a batch with complete coverage. An `incomplete`
    report keeps at least one case and says why the rest are missing. A
    `failed` report may keep its partial cases for inspection, and a
    `declined` report, whose execution never began, holds none.
    """

    format_version: ReportFormatVersion
    status: GenerationStatus
    reason: GenerationReason | None = None
    batch: SavedCaseBatch | None = None
    supporting_files: tuple[FileRef, ...] = ()

    @model_validator(mode="after")
    def _status_table(self) -> ExperimentReport:
        check_status(self.status, self.reason, self.batch)
        seen: set[str] = set()
        for ref in self.supporting_files:
            if ref.path in seen:
                raise ValueError(f"supporting file {ref.path!r} is listed twice")
            seen.add(ref.path)
        return self


class ExperimentRequest(BaseModel, frozen=True, extra="forbid"):
    """One task for an experiment agent: what to do, on which ARA, and where to write the report.

    The request does no filesystem checks; the generator that runs the agent
    owns them.
    """

    task: Text
    ara_path: Path
    output_schema: JsonSchema
    output_path: Path


class ExperimentFamily(BaseModel, frozen=True, extra="forbid"):
    """An experiment family: an instruction, its parameters' schema, and its case schema.

    `family_id` is also the family's `aratest.families` entry name.
    `params_model` validates a binding's parameters and `case_model` types the
    report's cases; `model_dump(mode="json")` omits both and is the metadata
    an agent reads. Build one with `define`, which derives `case_schema` and
    `params_schema` from the two models; a descriptor whose stored schemas
    disagree with its models is refused.
    """

    family_id: Text
    version: Text
    instruction: Text
    case_schema: SchemaRef
    params_schema: JsonSchema
    params_model: type[BaseModel] = Field(exclude=True)
    case_model: type[BaseModel] = Field(exclude=True)

    @model_validator(mode="after")
    def _schemas_match_models(self) -> ExperimentFamily:
        try:
            declared = schema_ref_of(self.case_model)
        except CaseSchemaError as error:
            raise ValueError(str(error)) from error
        if self.case_schema != declared:
            raise ValueError(
                f"case_schema {self.case_schema.id}@{self.case_schema.version} is not "
                f"{self.case_model.__qualname__}'s schema {declared.id}@{declared.version}"
            )
        if self.params_schema != self.params_model.model_json_schema():
            raise ValueError(
                f"params_schema is not the JSON schema of {self.params_model.__qualname__}"
            )
        return self

    @classmethod
    def define(
        cls,
        *,
        family_id: str,
        version: str,
        instruction: str,
        params_model: type[BaseModel],
        case_model: type[BaseModel],
    ) -> Self:
        """A family whose schemas are derived from `params_model` and `case_model`.

        Raise `CaseSchemaError` when `case_model` declares no `case_schema`.
        """

        return cls(
            family_id=family_id,
            version=version,
            instruction=instruction,
            case_schema=schema_ref_of(case_model),
            params_schema=params_model.model_json_schema(),
            params_model=params_model,
            case_model=case_model,
        )
