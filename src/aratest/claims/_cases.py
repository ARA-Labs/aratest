"""Cases, case batches, their coverage, and case-model schema identity.

A case model names its schema with a class variable::

    class RunBatch(BaseModel, frozen=True):
        case_schema: ClassVar[SchemaRef] = SchemaRef(id="aratest.run-batch", version="1")

The schema ID is chosen by the model's author and is independent of the
model's Python module, so saved batches and records stay loadable when the
model moves. It is also what an agent sees in its requested schema. A model
without a `case_schema` cannot be saved or loaded as a batch.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Annotated

from pydantic import BaseModel, Field, model_validator

from aratest.claims._json import FiniteJsonObject, lossless_json_object
from aratest.claims._text import NonEmptyText


class Case[C: BaseModel](BaseModel, frozen=True, extra="forbid"):
    """One case: an opaque identity and a value of the relation's case model.

    The `case_id` is what a `Witness` names when the case violates a claim.
    """

    case_id: NonEmptyText
    value: C


class SchemaRef(BaseModel, frozen=True, extra="forbid"):
    """A case model's stable, versioned schema identity."""

    id: NonEmptyText
    version: NonEmptyText


class CaseSchemaError(TypeError):
    """A case model has no `case_schema` class variable holding a `SchemaRef`."""

    def __init__(self, case_model: type[BaseModel]) -> None:
        super().__init__(
            f"case model {case_model.__qualname__} does not declare "
            "`case_schema: ClassVar[SchemaRef]`"
        )
        self.case_model = case_model


class CaseSchemaMismatch(ValueError):
    """Saved cases name a different schema than the case model they are loaded as."""

    def __init__(self, case_model: type[BaseModel], expected: SchemaRef, found: SchemaRef) -> None:
        super().__init__(
            f"case model {case_model.__qualname__} has schema "
            f"{expected.id}@{expected.version}, but the saved cases have schema "
            f"{found.id}@{found.version}"
        )
        self.case_model = case_model
        self.expected = expected
        self.found = found


class CaseModelMismatch(TypeError):
    """A case model, or a case value's exact type, is not the relation's case model.

    `case_id` names the offending case when a batch holds it, and is `None`
    when a caller supplied the wrong model to `bind`. Case values must have
    exactly the relation's case model: a subclass instance can carry fields
    that saving would drop, and replay would then check different data.
    """

    def __init__(
        self,
        expected: type[BaseModel],
        supplied: type[object],
        case_id: str | None = None,
    ) -> None:
        where = "" if case_id is None else f"case {case_id!r} has "
        super().__init__(
            f"{where}case model {supplied.__qualname__}, but the relation's case model "
            f"is {expected.__qualname__}"
        )
        self.expected = expected
        self.supplied = supplied
        self.case_id = case_id


def schema_ref_of(case_model: type[BaseModel]) -> SchemaRef:
    """The schema identity `case_model` declares in its `case_schema` class variable.

    Raise `CaseSchemaError` when the model declares none.
    """

    ref = getattr(case_model, "case_schema", None)
    if not isinstance(ref, SchemaRef):
        raise CaseSchemaError(case_model)
    return ref


class Coverage(BaseModel, frozen=True, extra="forbid"):
    """How many cases a producer meant to supply, and how many it did.

    `expected` is the number of cases the producer meant to supply, `obtained`
    the number in the batch, and `rejected` the cases it produced but dropped
    as unusable. Coverage is `complete` exactly when every expected case was
    obtained and none was rejected; incomplete coverage says why in
    `reasons`. A complete batch may be empty; the check gate withholds a
    verdict on it rather than passing it.
    """

    expected: Annotated[int, Field(ge=0)]
    obtained: Annotated[int, Field(ge=0)]
    rejected: Annotated[int, Field(ge=0)] = 0
    complete: bool
    reasons: tuple[NonEmptyText, ...] = ()

    @model_validator(mode="after")
    def _complete_means_complete(self) -> Coverage:
        if self.obtained > self.expected:
            raise ValueError(f"obtained {self.obtained} cases but expected only {self.expected}")
        if self.complete:
            if self.obtained != self.expected:
                raise ValueError(
                    f"complete coverage obtained {self.obtained} of {self.expected} cases"
                )
            if self.rejected > 0:
                raise ValueError(f"complete coverage rejected {self.rejected} cases")
            if self.reasons:
                raise ValueError("complete coverage gives no reasons for a shortfall")
        elif not self.reasons:
            raise ValueError("incomplete coverage must say why")
        return self


def _check_batch(case_ids: Sequence[str], coverage: Coverage) -> None:
    """Raise `ValueError` for a repeated case ID or a count that contradicts coverage."""

    seen: set[str] = set()
    for case_id in case_ids:
        if case_id in seen:
            raise ValueError(f"case {case_id!r} appears twice in the batch")
        seen.add(case_id)
    if coverage.obtained != len(case_ids):
        raise ValueError(
            f"coverage says {coverage.obtained} cases were obtained, "
            f"but the batch holds {len(case_ids)}"
        )


class SavedCase(BaseModel, frozen=True, extra="forbid"):
    """One case as JSON: its identity and its value's finite JSON data."""

    case_id: NonEmptyText
    value: FiniteJsonObject


class CaseBatch[C: BaseModel](BaseModel, frozen=True, extra="forbid"):
    """Typed cases of one schema, in order, with their coverage.

    Case order is significant and preserved: it is the order `observe` sees.
    Case IDs are distinct, and `coverage.obtained` counts the cases.
    """

    schema_ref: SchemaRef
    cases: tuple[Case[C], ...]
    coverage: Coverage

    @model_validator(mode="after")
    def _consistent(self) -> CaseBatch[C]:
        _check_batch([case.case_id for case in self.cases], self.coverage)
        return self

    @classmethod
    def of[M: BaseModel](
        cls, case_model: type[M], values: Mapping[str, M] | Iterable[M]
    ) -> CaseBatch[M]:
        """Build a complete batch of `case_model` values, in the order supplied.

        A mapping's keys become the case IDs; any other iterable, read once,
        gets `case-0`, `case-1`, and so on. Raise `CaseModelMismatch` naming
        the first case whose value is not exactly `case_model`, and
        `CaseSchemaError` when `case_model` declares no schema.

        The batch claims complete coverage: the producer asserts it supplied
        every case it meant to. That does not prove the declared population
        has no other members and does not change the check gates, so an empty
        batch still checks to `NoVerdict` with reason `no_cases`. Construct a
        `CaseBatch` directly to report incomplete coverage.
        """

        items = (
            list(values.items())
            if isinstance(values, Mapping)
            else [(f"case-{index}", value) for index, value in enumerate(values)]
        )
        for case_id, value in items:
            if type(value) is not case_model:
                raise CaseModelMismatch(case_model, type(value), case_id)
        case_type: type[Case[M]] = Case[case_model]  # type: ignore[valid-type]
        batch_type: type[CaseBatch[M]] = CaseBatch[case_model]  # type: ignore[valid-type]
        return batch_type(
            schema_ref=schema_ref_of(case_model),
            cases=tuple(case_type(case_id=case_id, value=value) for case_id, value in items),
            coverage=Coverage(expected=len(items), obtained=len(items), complete=True),
        )

    def saved(self) -> SavedCaseBatch:
        """The same batch with each case value as JSON data.

        Raise `ValueError` when a case value holds a non-finite number or
        does not validate back, through its model's JSON path, to an equal
        value.
        """

        return SavedCaseBatch(
            schema_ref=self.schema_ref,
            cases=tuple(
                SavedCase(
                    case_id=case.case_id,
                    value=lossless_json_object(case.value, f"case {case.case_id!r}"),
                )
                for case in self.cases
            ),
            coverage=self.coverage,
        )


class SavedCaseBatch(BaseModel, frozen=True, extra="forbid"):
    """A case batch as JSON payloads: the schema reference, the cases in order, and coverage.

    It is what a record and an experiment report hold. `typed` turns it back
    into a `CaseBatch` of the case model the schema reference names.
    """

    schema_ref: SchemaRef
    cases: tuple[SavedCase, ...]
    coverage: Coverage

    @model_validator(mode="after")
    def _consistent(self) -> SavedCaseBatch:
        _check_batch([case.case_id for case in self.cases], self.coverage)
        return self

    def typed[C: BaseModel](self, case_model: type[C]) -> CaseBatch[C]:
        """The cases as values of `case_model`, in order.

        Raise `CaseSchemaMismatch`, before reading any payload, when the
        saved schema is not `case_model`'s, and `CaseSchemaError` when
        `case_model` declares no schema. Each payload is validated through
        the model's JSON path, the same path saving round-trips through.
        """

        expected = schema_ref_of(case_model)
        if self.schema_ref != expected:
            raise CaseSchemaMismatch(case_model, expected, self.schema_ref)
        # Parametrize by the runtime class, so Pydantic validates each value
        # as `case_model`; mypy cannot follow a class held in a variable.
        case_type: type[Case[C]] = Case[case_model]  # type: ignore[valid-type]
        batch_type: type[CaseBatch[C]] = CaseBatch[case_model]  # type: ignore[valid-type]
        return batch_type(
            schema_ref=self.schema_ref,
            cases=tuple(
                case_type(
                    case_id=saved.case_id,
                    value=case_model.model_validate_json(json.dumps(saved.value, allow_nan=False)),
                )
                for saved in self.cases
            ),
            coverage=self.coverage,
        )
