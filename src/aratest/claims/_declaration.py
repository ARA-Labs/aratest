"""The declaration: which relation a claim is tested by, and with which operands."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated

from pydantic import (
    BaseModel,
    BeforeValidator,
    JsonValue,
    RootModel,
    SerializeAsAny,
    model_validator,
)

from aratest.claims._json import require_finite
from aratest.claims._text import NonEmptyText


class Provenance(BaseModel, frozen=True, extra="forbid"):
    """Who declared how a claim is tested."""

    author: NonEmptyText
    model: NonEmptyText | None = None


class DomainData(RootModel[dict[str, JsonValue]], frozen=True):
    """A declaration's domain as a JSON object, independent of any relation.

    The root is the domain object itself, so every string key survives,
    including keys that name model attributes. Validation copies the input
    mapping, so later changes to the caller's mapping do not reach it.
    Non-finite numbers are rejected: JSON cannot carry them, and they must not
    silently become `null`.
    """

    @model_validator(mode="after")
    def _finite(self) -> DomainData:
        require_finite(self.root, "$")
        return self


def _as_domain_data(value: object) -> object:
    """Normalize a typed domain model or JSON object mapping to `DomainData`."""

    if isinstance(value, DomainData):
        return DomainData.model_validate(value.model_dump(mode="json"))
    if isinstance(value, BaseModel):
        require_finite(value.model_dump(mode="python", round_trip=True), "$")
        return DomainData.model_validate(value.model_dump(mode="json", round_trip=True))
    if isinstance(value, Mapping):
        return DomainData.model_validate(dict(value))
    raise ValueError(
        f"a declaration domain is a Pydantic model or a JSON object, not {type(value).__name__}"
    )


class Declaration(BaseModel, frozen=True, extra="forbid"):
    """One property of one claim: the relation `kind` and its operands.

    `domain` accepts a typed domain model or its JSON object data and always
    holds `DomainData` after validation, so a declaration built in memory and
    one reloaded from JSON hold equal data. A pending or unclassified kind has
    no domain model, so the relation's typed domain exists only on the bound
    claim, which validates this data through the relation's `domain_model`.
    """

    claim_id: NonEmptyText
    kind: NonEmptyText
    domain: Annotated[SerializeAsAny[BaseModel], BeforeValidator(_as_domain_data)]
    provenance: Provenance | None = None
