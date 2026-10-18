"""Source identities, sealed registrations and saved reference-agreement observations."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Annotated, ClassVar, Final, Literal, Self

from pydantic import BaseModel, Field, FiniteFloat, JsonValue, model_validator

from aratest.claims import SchemaRef
from aratest.claims._json import require_finite
from aratest.claims._text import NonEmptyText

TensorDtype = Literal["bool", "int32", "int64", "float32", "float64"]
NonnegativeInt = Annotated[int, Field(ge=0, strict=True)]
StrictInt = Annotated[int, Field(strict=True)]
ComparisonCondition = Literal["shape", "dtype", "value"]

_DTYPE_WIDTHS: Final[dict[TensorDtype, int]] = {
    "bool": 1,
    "int32": 4,
    "int64": 8,
    "float32": 4,
    "float64": 8,
}


def agreement_digest(value: JsonValue) -> str:
    """Seal finite JSON with sorted keys and canonical UTF-8 encoding."""
    require_finite(value, "$")
    canonical = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SourceIdentity(BaseModel, frozen=True, extra="forbid"):
    """Producer-verified source identity; paths are metadata, never opened here."""

    path: NonEmptyText
    sha256: NonEmptyText


class ComputationIdentity(BaseModel, frozen=True, extra="forbid"):
    """A source-backed entry point under a fixed configuration.

    ``supplied_implementation`` identifies supplied bytes without asserting that
    they are pristine author-shipped code.
    """

    computation_id: NonEmptyText
    entry_point: NonEmptyText
    provenance: Literal[
        "author_shipped", "official_solution", "library_reference", "supplied_implementation"
    ]
    files: tuple[SourceIdentity, ...]
    configuration_digest: NonEmptyText
    source_anchors: tuple[NonEmptyText, ...]

    @model_validator(mode="after")
    def _coherent_sources(self) -> Self:
        by_path: dict[str, str] = {}
        for source in self.files:
            if source.path in by_path and by_path[source.path] != source.sha256:
                raise ValueError("one source path cannot name different source bytes")
            by_path[source.path] = source.sha256
        return self


class TensorSnapshot(BaseModel, frozen=True, extra="forbid"):
    """Logical elements in little-endian bytes, including nonfinite floating outputs."""

    shape: tuple[NonnegativeInt, ...]
    dtype: TensorDtype
    device: NonEmptyText
    byte_order: Literal["little"] = "little"
    data_hex: str

    @model_validator(mode="after")
    def _canonical_payload(self) -> Self:
        data = bytes.fromhex(self.data_hex)
        if data.hex() != self.data_hex:
            raise ValueError("tensor bytes must be canonical lowercase hexadecimal")
        expected = math.prod(self.shape) * _DTYPE_WIDTHS[self.dtype]
        if len(data) != expected:
            raise ValueError(f"tensor payload has {len(data)} bytes, expected {expected}")
        return self


class TensorLayout(BaseModel, frozen=True, extra="forbid"):
    """The actual execution view, distinct from the snapshot's logical-element bytes."""

    strides: tuple[StrictInt, ...]
    storage_offset: NonnegativeInt
    contiguous: Annotated[bool, Field(strict=True)]


class AgreementInput(BaseModel, frozen=True, extra="forbid"):
    """One predeclared payload; relabeling it does not create a distinct domain member."""

    input_id: NonEmptyText
    tensors: dict[NonEmptyText, TensorSnapshot]
    arguments: dict[NonEmptyText, JsonValue]
    layouts: dict[NonEmptyText, TensorLayout]
    state_ids: dict[NonEmptyText, NonEmptyText]
    input_digest: NonEmptyText

    @model_validator(mode="after")
    def _sealed_payload(self) -> Self:
        for name, argument in self.arguments.items():
            if isinstance(argument, list | dict):
                raise ValueError(f"argument {name!r} must be a JSON scalar")
        require_finite(self.arguments, "$.arguments")
        if self.tensors.keys() != self.layouts.keys():
            raise ValueError("every named tensor requires exactly one execution layout")
        for name, tensor in self.tensors.items():
            if len(self.layouts[name].strides) != len(tensor.shape):
                raise ValueError(f"layout rank differs from tensor {name!r}")
        payload = self.model_dump(mode="json", exclude={"input_id", "input_digest"})
        if agreement_digest(payload) != self.input_digest:
            raise ValueError("input digest does not match the saved payload")
        return self


class RegisteredInput(BaseModel, frozen=True, extra="forbid"):
    """A sealed input and the reference output contract registered before execution."""

    input: AgreementInput
    output_shape: tuple[NonnegativeInt, ...]
    output_dtype: TensorDtype


class ExactComparison(BaseModel, frozen=True, extra="forbid"):
    """Numerical equality of saved values; opposite signed zeros compare equal."""

    mode: Literal["exact"] = "exact"


class AbsoluteComparison(BaseModel, frozen=True, extra="forbid"):
    """Only a source-justified finite absolute tolerance is admitted."""

    mode: Literal["absolute"] = "absolute"
    tolerance: Annotated[FiniteFloat, Field(ge=0)]
    source_anchor: NonEmptyText
    justification: NonEmptyText


class DomainCoverage(BaseModel, frozen=True, extra="forbid"):
    """Source-domain completeness is declared externally, never inferred from samples."""

    mode: Literal["sampled", "finite_exhaustive"]
    description: NonEmptyText
    completeness_basis: NonEmptyText | None = None
    source_anchors: tuple[NonEmptyText, ...]

    @model_validator(mode="after")
    def _finite_basis(self) -> Self:
        if self.mode == "finite_exhaustive" and (
            self.completeness_basis is None or not self.source_anchors
        ):
            raise ValueError("finite exhaustion requires a completeness basis and source anchors")
        return self


class AgreementDomain(BaseModel, frozen=True, extra="forbid"):
    """The source obligation, comparison and complete pre-execution registration."""

    obligation: NonEmptyText
    source_domain: NonEmptyText
    preconditions: tuple[NonEmptyText, ...]
    implementation: ComputationIdentity
    reference: ComputationIdentity
    arithmetic: NonEmptyText
    comparison: Annotated[ExactComparison | AbsoluteComparison, Field(discriminator="mode")]
    coverage: DomainCoverage
    inputs: tuple[RegisteredInput, ...]
    environment_digest: NonEmptyText
    registration_digest: NonEmptyText

    @model_validator(mode="after")
    def _sealed_registration(self) -> Self:
        if self.implementation.provenance == "library_reference":
            raise ValueError("a library reference cannot be the implementation under test")
        if (
            self.implementation.computation_id == self.reference.computation_id
            and self.implementation != self.reference
        ):
            raise ValueError("one computation identity cannot describe different computations")
        by_path: dict[str, str] = {}
        for identity in (self.implementation, self.reference):
            for source in identity.files:
                if source.path in by_path and by_path[source.path] != source.sha256:
                    raise ValueError("implementation and reference disagree on shared source bytes")
                by_path[source.path] = source.sha256
        input_ids = {member.input.input_id for member in self.inputs}
        input_digests = {member.input.input_digest for member in self.inputs}
        if len(input_ids) != len(self.inputs):
            raise ValueError("registered input identities must be unique")
        if len(input_digests) != len(self.inputs):
            raise ValueError("registered input payloads must be distinct, not relabeled aliases")
        payload = self.model_dump(mode="json", exclude={"registration_digest"})
        if agreement_digest(payload) != self.registration_digest:
            raise ValueError("registration digest does not match the saved domain")
        return self


class AgreementCase(BaseModel, frozen=True, extra="forbid"):
    """A completed execution saved in full, sufficient for comparison without source access."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="aratest.reference-agreement-case", version="1")

    registration_digest: NonEmptyText
    input: AgreementInput
    implementation: ComputationIdentity
    reference: ComputationIdentity
    candidate_output: TensorSnapshot
    reference_output: TensorSnapshot
    environment_digest: NonEmptyText


class AgreementMark(BaseModel, frozen=True, extra="forbid"):
    """A hashable canonical trace; case labels do not define conflict or coverage identity."""

    registration_digest: NonEmptyText
    input_id: NonEmptyText
    input_digest: NonEmptyText
    case_id: NonEmptyText
    failed_condition: ComparisonCondition | None
    detail: NonEmptyText


class AgreementState(BaseModel, frozen=True, extra="forbid"):
    """Idempotent set union retains all completed observations, including conflicting ones."""

    marks: frozenset[AgreementMark] = frozenset()
