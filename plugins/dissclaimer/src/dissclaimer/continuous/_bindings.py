"""The binding plan: which family bindings of an ARA can run, and which properties they check.

For each claim whose spec entry lists `families`, each family binding is
looked up and its parameters validated. Each property of the claim is
routed: a pending or unclassified kind, or one whose binding fails, is not
checkable; a relation whose case model is not the family's is incompatible
and never bound, so another family's cases are never reinterpreted. A
binding with nothing compatible to check is unschedulable, so no money is
spent on cases nothing reads.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic import JsonValue, ValidationError

from aratest.ara import AraArtifact
from aratest.claims import (
    BindingError,
    BoundClaim,
    Declaration,
    FamilyBinding,
    Pending,
    RelationIdentity,
    RelationRegistry,
    Unclassified,
    bind,
    relation_source_digest,
)
from aratest.experiments import (
    ExperimentFamily,
    FamilyRegistry,
    FamilyVersionMismatch,
    UnknownFamily,
)
from aratest.persistence import canonical_model_digest
from dissclaimer.continuous._findings import finding_key, property_key
from dissclaimer.continuous._models import (
    BindingKey,
    FamilyIdentity,
    PlanSummary,
    SkippedProperty,
    UnschedulableBinding,
    json_digest,
)


@dataclass(frozen=True, slots=True)
class PlannedProperty:
    """One compatible property of a binding, bound and ready to check its family's cases."""

    claim: BoundClaim[Any]
    declaration: Declaration
    relation: RelationIdentity
    property_key: str
    finding_key: str


@dataclass(frozen=True, slots=True)
class PlannedBinding:
    """One schedulable family binding: its family, validated parameters, and properties."""

    key: BindingKey
    binding: FamilyBinding
    family: ExperimentFamily
    properties: tuple[PlannedProperty, ...]


@dataclass(frozen=True, slots=True)
class BindingPlan:
    """Every family binding of an ARA, what can run, and what cannot and why."""

    runnable: tuple[PlannedBinding, ...]
    keys: tuple[BindingKey, ...]
    summary: PlanSummary
    relations: tuple[RelationIdentity, ...]
    families: tuple[FamilyIdentity, ...]
    warnings: tuple[str, ...]

    def get(self, key: BindingKey) -> PlannedBinding | None:
        """The runnable binding of `key`, or `None` when it is not runnable."""

        return next((planned for planned in self.runnable if planned.key == key), None)


def _params_json(binding: FamilyBinding) -> dict[str, JsonValue]:
    return {key: value for key, value in binding.params.items()}


def _route_skip(
    declaration: Declaration,
    family: ExperimentFamily,
    key: BindingKey,
    registry: RelationRegistry,
) -> tuple[Any, SkippedProperty | None]:
    """The relation `declaration` routes to, or why it is skipped under `family`."""

    route = registry.route(declaration.kind)
    if isinstance(route, Pending | Unclassified):
        reason = "pending" if isinstance(route, Pending) else "unclassified"
        return None, SkippedProperty(
            key=key,
            claim_id=declaration.claim_id,
            kind=declaration.kind,
            reason="not_checkable",
            detail=f"{reason}: no relation decides kind {declaration.kind!r}",
        )
    if route.case_model is not family.case_model:
        return None, SkippedProperty(
            key=key,
            claim_id=declaration.claim_id,
            kind=declaration.kind,
            reason="incompatible",
            detail=(
                f"the relation reads {route.case_model.__qualname__} cases, but family "
                f"{family.family_id!r} produces {family.case_model.__qualname__}"
            ),
        )
    return route, None


def build_plan(
    artifact: AraArtifact,
    *,
    families: FamilyRegistry,
    relations: RelationRegistry,
) -> BindingPlan:
    """The binding plan of `artifact` under the given families and relations.

    Raise `DeclarationError` for a domain its relation refuses (as `aratest
    test` does), and let a relation that cannot be loaded or digested raise
    its `EntryPointError` or `RelationDigestError`.
    """

    declarations = artifact.declarations()
    runnable: list[PlannedBinding] = []
    keys: dict[BindingKey, None] = {}
    unschedulable: list[UnschedulableBinding] = []
    skipped: list[SkippedProperty] = []
    warnings: list[str] = []
    without_families: list[str] = []
    relation_ids: dict[str, RelationIdentity] = {}
    family_ids: dict[tuple[str, str], FamilyIdentity] = {}

    for claim in artifact.spec.claims:
        if not claim.families:
            without_families.append(claim.claim_id)
            continue
        claim_declarations = [d for d in declarations if d.claim_id == claim.claim_id]
        for binding in claim.families:
            raw_digest = json_digest(_params_json(binding))
            unvalidated = BindingKey(
                claim_id=claim.claim_id,
                family_id=binding.family_id,
                family_version=binding.version,
                params_digest=raw_digest,
            )
            try:
                family = families.get(binding.family_id, binding.version)
            except (UnknownFamily, FamilyVersionMismatch) as error:
                keys.setdefault(unvalidated)
                unschedulable.append(UnschedulableBinding(key=unvalidated, reason=str(error)))
                continue
            try:
                params = family.params_model.model_validate_json(json.dumps(binding.params))
            except ValidationError as error:
                keys.setdefault(unvalidated)
                unschedulable.append(
                    UnschedulableBinding(
                        key=unvalidated, reason=f"invalid family parameters: {error}"
                    )
                )
                continue
            params_json: dict[str, JsonValue] = params.model_dump(mode="json")
            key = BindingKey(
                claim_id=claim.claim_id,
                family_id=family.family_id,
                family_version=family.version,
                params_digest=json_digest(params_json),
            )
            if key in keys:
                warnings.append(
                    f"claim {claim.claim_id!r} lists family {family.family_id!r} with the same "
                    "parameters twice; it runs once"
                )
                continue
            keys[key] = None
            properties: dict[str, PlannedProperty] = {}
            for declaration in claim_declarations:
                relation, skip = _route_skip(declaration, family, key, relations)
                if skip is not None:
                    skipped.append(skip)
                    continue
                try:
                    bound = bind(
                        declaration, artifact, case_model=family.case_model, relations=relations
                    )
                except BindingError as error:
                    skipped.append(
                        SkippedProperty(
                            key=key,
                            claim_id=declaration.claim_id,
                            kind=declaration.kind,
                            reason="not_checkable",
                            detail=f"{error.no_verdict.reason}: {error.no_verdict.detail}",
                        )
                    )
                    continue
                identity = RelationIdentity(
                    kind=relation.kind,
                    version=relation.version,
                    source_digest=relation_source_digest(relation),
                )
                domain: dict[str, JsonValue] = relation.domain_model.model_validate_json(
                    declaration.domain.model_dump_json()
                ).model_dump(mode="json")
                pkey = property_key(claim.claim_id, relation.kind, relation.version, domain)
                if pkey in properties:
                    warnings.append(
                        f"claim {claim.claim_id!r} declares one {relation.kind!r} property "
                        "twice; it is checked once"
                    )
                    skipped.append(
                        SkippedProperty(
                            key=key,
                            claim_id=declaration.claim_id,
                            kind=declaration.kind,
                            reason="duplicate",
                            detail="the same property is declared twice",
                        )
                    )
                    continue
                relation_ids[relation.kind] = identity
                properties[pkey] = PlannedProperty(
                    claim=bound,
                    declaration=declaration,
                    relation=identity,
                    property_key=pkey,
                    finding_key=finding_key(
                        claim.claim_id, relation.kind, relation.version, domain, key, params_json
                    ),
                )
            if not properties:
                unschedulable.append(
                    UnschedulableBinding(
                        key=key, reason="nothing to check: no compatible, bindable property"
                    )
                )
                continue
            family_ids[(family.family_id, family.version)] = FamilyIdentity(
                family_id=family.family_id,
                version=family.version,
                descriptor_sha256=canonical_model_digest(family),
            )
            runnable.append(PlannedBinding(key, binding, family, tuple(properties.values())))

    return BindingPlan(
        runnable=tuple(runnable),
        keys=tuple(sorted(keys, key=_order)),
        summary=PlanSummary(
            unschedulable=tuple(unschedulable),
            skipped=tuple(skipped),
            claims_without_families=tuple(without_families),
        ),
        relations=tuple(relation_ids[kind] for kind in sorted(relation_ids)),
        families=tuple(family_ids[pair] for pair in sorted(family_ids)),
        warnings=tuple(warnings),
    )


def _order(key: BindingKey) -> tuple[str, str, str, str]:
    return (key.claim_id, key.family_id, key.family_version, key.params_digest)
