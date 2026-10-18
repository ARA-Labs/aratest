"""Build the report schema an agent is asked for, and the request that asks for it."""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError, create_model

from aratest.claims import Coverage, FamilyBinding, schema_ref_of
from aratest.experiments._schemas import (
    STATUS_RULES,
    ExperimentFamily,
    ExperimentRequest,
    FileRef,
    GenerationReason,
    GenerationStatus,
    JsonSchema,
    ReportFormatVersion,
    StatusRule,
    Text,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class FamilyBindingMismatch(ValueError):
    """A binding names another family, or another version, than the family it is given to."""

    def __init__(self, family: ExperimentFamily, binding: FamilyBinding) -> None:
        super().__init__(
            f"the binding names family {binding.family_id!r} version {binding.version!r}, "
            f"but the family is {family.family_id!r} version {family.version!r}"
        )
        self.family_id = family.family_id
        self.version = family.version
        self.binding = binding


class FamilyParamsInvalid(ValueError):
    """A binding's parameters do not validate against its family's `params_model`.

    `detail` holds the validation error text.
    """

    def __init__(self, family: ExperimentFamily, detail: str) -> None:
        super().__init__(
            f"the parameters for family {family.family_id!r} version {family.version!r} "
            f"are invalid: {detail}"
        )
        self.family_id = family.family_id
        self.version = family.version
        self.detail = detail


@functools.cache
def _report_model(case_model: type[BaseModel]) -> type[BaseModel]:
    """The terminal report for `case_model`, as one model with stable names for an agent.

    It types each case value as `case_model` and fixes the batch's schema
    reference to `case_model`'s. It exists to generate the schema; reports
    are read through `ExperimentReport`.
    """

    ref = schema_ref_of(case_model)
    name = case_model.__name__
    # A `Literal` of a runtime value, which Pydantic reads as a constant. It is
    # no static type, so it is passed as `Any`.
    id_type: Any = Literal[ref.id]
    version_type: Any = Literal[ref.version]
    ref_model = create_model(
        f"SchemaRef_{name}",
        __config__=_FROZEN,
        id=(id_type, ...),
        version=(version_type, ...),
    )
    case_type = create_model(
        f"Case_{name}", __config__=_FROZEN, case_id=(Text, ...), value=(case_model, ...)
    )
    batch_type = create_model(
        f"CaseBatch_{name}",
        __config__=_FROZEN,
        schema_ref=(ref_model, ...),
        cases=(tuple[case_type, ...], ...),  # type: ignore[valid-type]
        coverage=(Coverage, ...),
    )
    fields: dict[str, Any] = {
        "format_version": (ReportFormatVersion, ...),
        "status": (GenerationStatus, ...),
        "reason": (GenerationReason | None, None),
        "batch": (batch_type | None, None),
        "supporting_files": (tuple[FileRef, ...], ()),
    }
    return create_model(f"ExperimentReport_{name}", __config__=_FROZEN, **fields)


def _status_branch(status: GenerationStatus, rule: StatusRule) -> dict[str, JsonValue]:
    """The JSON Schema branch that holds a report of `status` to `rule`."""

    properties: dict[str, JsonValue] = {"status": {"const": status}}
    required: list[JsonValue] = ["status"]
    if rule.reason == "absent":
        properties["reason"] = {"type": "null"}
    else:
        codes: list[JsonValue] = [str(code) for code in sorted(rule.reason_codes)]
        properties["reason"] = {
            "type": "object",
            "properties": {"code": {"enum": codes}},
            "required": ["code"],
        }
        required.append("reason")
    reasons: dict[str, JsonValue] = {"maxItems": 0} if rule.coverage_complete else {"minItems": 1}
    batch_properties: dict[str, JsonValue] = {
        "coverage": {
            "type": "object",
            "properties": {"complete": {"const": rule.coverage_complete}, "reasons": reasons},
            "required": ["complete"],
        }
    }
    if rule.min_cases > 0:
        batch_properties["cases"] = {"minItems": rule.min_cases}
    batch: dict[str, JsonValue] = {"type": "object", "properties": batch_properties}
    match rule.batch:
        case "absent":
            properties["batch"] = {"type": "null"}
        case "optional":
            properties["batch"] = {"anyOf": [{"type": "null"}, batch]}
        case "required":
            properties["batch"] = batch
            required.append("batch")
    return {"properties": properties, "required": required}


def report_schema(case_model: type[BaseModel]) -> JsonSchema:
    """The JSON schema of a terminal experiment report whose cases are `case_model` values.

    The batch's cases validate as `case_model`, and its schema reference is
    fixed to `case_model`'s `case_schema`. A `oneOf` over the statuses states
    `STATUS_RULES`, the table the reader enforces: which reasons each status
    allows and whether it needs, may hold, or must omit a batch, with which
    coverage. Rules JSON Schema cannot state, such as unique case IDs, a
    case count equal to `coverage.obtained`, unique keys, and finite numbers,
    are enforced by the reader. Each call returns a fresh dictionary.

    Raise `CaseSchemaError` when `case_model` declares no `case_schema`.
    """

    schema = _report_model(case_model).model_json_schema()
    schema["oneOf"] = [_status_branch(status, rule) for status, rule in STATUS_RULES.items()]
    return schema


def experiment_request(
    family: ExperimentFamily,
    binding: FamilyBinding,
    *,
    ara_path: Path,
    output_path: Path,
) -> ExperimentRequest:
    """The request that asks an agent to run `family` with `binding`'s parameters on an ARA.

    Raise `FamilyBindingMismatch` when the binding names another family ID or
    version, and `FamilyParamsInvalid` when its parameters do not validate
    against `family.params_model`. The task text is the family's
    instruction, its identity, the validated parameters as JSON, and where
    to write the report that `output_schema` describes.
    """

    if (binding.family_id, binding.version) != (family.family_id, family.version):
        raise FamilyBindingMismatch(family, binding)
    try:
        params = family.params_model.model_validate_json(json.dumps(binding.params))
    except ValidationError as error:
        raise FamilyParamsInvalid(family, str(error)) from error
    params_text = json.dumps(params.model_dump(mode="json"), sort_keys=True, indent=2)
    task = (
        f"{family.instruction}\n\n"
        f"Family: {family.family_id}, version {family.version}.\n\n"
        f"Parameters:\n{params_text}\n\n"
        f"Write the report described by output_schema, as JSON, to {output_path}."
    )
    return ExperimentRequest(
        task=task,
        ara_path=ara_path,
        output_schema=report_schema(family.case_model),
        output_path=output_path,
    )
