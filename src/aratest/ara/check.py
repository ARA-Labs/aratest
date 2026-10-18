"""`check_spec`: every property of a loaded spec that would not bind, and why."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from aratest.claims import (
    BindingError,
    Declaration,
    DeclarationError,
    DeclaringArtifact,
    Pending,
    Relation,
    RelationRegistry,
    Unclassified,
    bind,
)

SpecCheckReason = Literal["unclassified", "pending", "invalid_domain", "missing_evidence"]
"""Why a declared property does not bind.

`unclassified`, `pending`, and `missing_evidence` are the `NoVerdict` reasons
binding gives; `invalid_domain` is a domain the routed relation rejects.
"""


class SpecCheckProblem(BaseModel, frozen=True, extra="forbid"):
    """One property that does not bind.

    `property_index` is the property's 0-based position among its claim's
    properties. `detail` is for the researcher.
    """

    claim_id: str
    property_index: Annotated[int, Field(ge=0)]
    kind: str
    reason: SpecCheckReason
    detail: str


def _problem(
    declaration: Declaration, index: int, reason: SpecCheckReason, detail: str
) -> SpecCheckProblem:
    return SpecCheckProblem(
        claim_id=declaration.claim_id,
        property_index=index,
        kind=declaration.kind,
        reason=reason,
        detail=detail,
    )


def _bind_problem(
    declaration: Declaration,
    index: int,
    route: Relation[Any, Any, Any],
    registry: RelationRegistry,
    artifact: DeclaringArtifact,
) -> SpecCheckProblem | None:
    try:
        bind(declaration, artifact, case_model=route.case_model, relations=registry)
    except BindingError as err:
        reason = err.no_verdict.reason
        match reason:
            case "pending" | "unclassified" | "missing_evidence":
                return _problem(declaration, index, reason, err.no_verdict.detail)
            case _:
                raise
    except DeclarationError as err:
        return _problem(declaration, index, "invalid_domain", str(err))
    return None


def check_spec(
    artifact: DeclaringArtifact, *, relations: RelationRegistry | None = None
) -> tuple[SpecCheckProblem, ...]:
    """Bind every declared property against `artifact`, and report each one that does not bind.

    Each kind is routed through `relations` (the installed relations by
    default). A pending or unclassified kind is reported without binding;
    otherwise the property is bound with its relation's own case model, and
    a `BindingError` or `DeclarationError` becomes a problem. Every property
    is checked; problems are sorted by claim, then property position.
    """

    registry = relations if relations is not None else RelationRegistry.default()
    problems: list[SpecCheckProblem] = []
    positions: dict[str, int] = {}
    for declaration in artifact.declarations():
        index = positions.get(declaration.claim_id, 0)
        positions[declaration.claim_id] = index + 1
        route = registry.route(declaration.kind)
        if isinstance(route, Pending):
            detail = f"no relation implements kind {declaration.kind!r} yet"
            problems.append(_problem(declaration, index, "pending", detail))
        elif isinstance(route, Unclassified):
            detail = f"no relation is registered for kind {declaration.kind!r}"
            problems.append(_problem(declaration, index, "unclassified", detail))
        else:
            found = _bind_problem(declaration, index, route, registry, artifact)
            if found is not None:
                problems.append(found)
    return tuple(sorted(problems, key=lambda item: (item.claim_id, item.property_index)))
