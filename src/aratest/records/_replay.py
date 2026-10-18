"""Replay: recheck every property of a saved record with the installed relations.

Replay reruns observe, fold, and refine on each saved batch with the saved
binding, through the same evaluator `check` uses. The recorded outcome is
comparison data, shown next to the recomputed one; it is never returned as
the answer.

Record contents are data only. The caller supplies the trusted relations;
nothing in a record (a module name, a path, an entry-point target, or a
revision) authorizes an import, an artifact read, or running code. Replay
never calls a generator, an agent, or `Relation.bind`.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, FiniteFloat, ValidationError, model_validator

from aratest.claims import (
    Binding,
    BoundInputs,
    CaseBatch,
    CaseSchemaError,
    CaseSchemaMismatch,
    CheckRecord,
    ClaimResult,
    Outcome,
    Pending,
    PropertyCheck,
    Refinement,
    Relation,
    RelationIdentity,
    RelationRegistry,
    SavedBinding,
    Unclassified,
    Violated,
    relation_source_digest,
    schema_ref_of,
)
from aratest.claims._bind import _bound_from_parts
from aratest.records._errors import RelationDriftWarning, ReplayCompatibilityError

IncompatibilityReason = Literal[
    "missing_kind", "pending_kind", "version_mismatch", "schema_mismatch"
]
"""Why a recorded check cannot be replayed by the supplied relations."""


class Incompatibility(BaseModel, frozen=True, extra="forbid"):
    """One recorded check the supplied relations cannot replay, and why.

    `installed_version` is the supplied relation's version, or `None` when
    no relation decides the kind.
    """

    check_index: int
    claim_id: str
    kind: str
    reason: IncompatibilityReason
    recorded_version: str
    installed_version: str | None
    detail: str


class ReplayEntry(BaseModel, frozen=True, extra="forbid"):
    """One replayed check: the recorded result next to the recomputed one.

    `recorded_relation` is the identity saved in the record. `recomputed` is
    the result of rerunning the check with the installed relation; it and
    its record carry the installed identity, whose digest is
    `current_digest`.
    """

    check_index: int
    claim_id: str
    recorded_relation: RelationIdentity
    current_digest: str
    recorded_outcome: Outcome
    recorded_refinement: Refinement | None
    recorded_statistic: FiniteFloat | None
    recomputed: ClaimResult

    @model_validator(mode="after")
    def _same_check(self) -> ReplayEntry:
        installed = self.recomputed.relation
        if self.recomputed.claim_id != self.claim_id:
            raise ValueError(
                f"the recomputed result is for claim {self.recomputed.claim_id!r}, "
                f"not {self.claim_id!r}"
            )
        if (installed.kind, installed.version) != (
            self.recorded_relation.kind,
            self.recorded_relation.version,
        ):
            raise ValueError("the recomputed result was decided by another relation version")
        if installed.source_digest != self.current_digest:
            raise ValueError("the recomputed result does not carry the current source digest")
        return self

    @property
    def drift(self) -> bool:
        """True when the installed source digest is not the recorded one.

        A record without a digest counts as drift.
        """

        return self.recorded_relation.source_digest != self.current_digest

    @property
    def matches(self) -> bool:
        """True when the recomputed outcome, refinement, and statistic equal the recorded ones."""

        return (
            self.recomputed.outcome == self.recorded_outcome
            and self.recomputed.refinement == self.recorded_refinement
            and self.recomputed.statistic == self.recorded_statistic
        )


class ReplayReport(BaseModel, frozen=True, extra="forbid"):
    """Every check of a record, replayed, in record order."""

    entries: tuple[ReplayEntry, ...]

    @property
    def failed(self) -> tuple[ReplayEntry, ...]:
        """The entries whose recomputed outcome is `Violated`."""

        return tuple(
            entry for entry in self.entries if isinstance(entry.recomputed.outcome, Violated)
        )

    @property
    def mismatched(self) -> tuple[ReplayEntry, ...]:
        """The entries whose recomputed result differs from the recorded one."""

        return tuple(entry for entry in self.entries if not entry.matches)


@dataclass(frozen=True, slots=True)
class _Prepared:
    """A recorded check rebuilt against its installed relation, ready to evaluate."""

    index: int
    check: PropertyCheck
    relation: Relation[Any, Any, Any]
    binding: Binding[Any, Any]
    batch: CaseBatch[Any]


def _incompatible(
    index: int,
    check: PropertyCheck,
    reason: IncompatibilityReason,
    detail: str,
    installed_version: str | None = None,
) -> Incompatibility:
    return Incompatibility(
        check_index=index,
        claim_id=check.inputs.declaration.claim_id,
        kind=check.inputs.relation.kind,
        reason=reason,
        recorded_version=check.inputs.relation.version,
        installed_version=installed_version,
        detail=detail,
    )


def _rebuild(
    index: int, check: PropertyCheck, relation: Relation[Any, Any, Any]
) -> _Prepared | Incompatibility:
    """The typed binding and batch of `check` under `relation`, or why they cannot be rebuilt.

    The saved schema must be the relation's case schema; the saved binding
    and every case must validate through the relation's models and save
    back to exactly the recorded data; and the declaration's domain,
    validated by the relation, must equal the bound domain.
    """

    version = relation.version

    def mismatch(detail: str) -> Incompatibility:
        return _incompatible(index, check, "schema_mismatch", detail, version)

    try:
        schema = schema_ref_of(relation.case_model)
    except CaseSchemaError as err:
        return mismatch(str(err))
    if schema != check.inputs.case_schema:
        return mismatch(
            f"the record's cases have schema "
            f"{check.inputs.case_schema.id}@{check.inputs.case_schema.version}, "
            f"but the relation's have {schema.id}@{schema.version}"
        )

    saved = check.inputs.binding
    # Parametrize by the runtime classes; mypy cannot follow a class held in
    # an attribute.
    domain_model = relation.domain_model
    case_model = relation.case_model
    binding_type: type[Binding[Any, Any]] = Binding[domain_model, case_model]  # type: ignore[valid-type]
    try:
        binding = binding_type.model_validate_json(saved.model_dump_json())
        resaved = SavedBinding.of(binding)
    except ValueError as err:
        return mismatch(f"the saved binding is not valid for the relation's domain: {err}")
    if resaved != saved:
        return mismatch(
            "the saved binding does not survive validation by the relation's domain model unchanged"
        )
    try:
        declared = domain_model.model_validate_json(
            check.inputs.declaration.domain.model_dump_json()
        )
    except ValidationError as err:
        return mismatch(f"the declared domain is not valid for the relation: {err}")
    if declared != binding.domain:
        return mismatch("the declared domain does not validate to the bound domain")

    try:
        batch = check.batch.typed(case_model)
        resaved_batch = batch.saved()
    except (CaseSchemaMismatch, ValueError) as err:
        return mismatch(f"the saved cases are not valid for the relation's case model: {err}")
    if resaved_batch != check.batch:
        return mismatch(
            "the saved cases do not survive validation by the relation's case model unchanged"
        )
    return _Prepared(index=index, check=check, relation=relation, binding=binding, batch=batch)


def _prepare(record: CheckRecord, relations: RelationRegistry) -> tuple[_Prepared, ...]:
    """Every check of `record` rebuilt against its relation; raise if any cannot be."""

    prepared: list[_Prepared] = []
    incompatibilities: list[Incompatibility] = []
    for index, check in enumerate(record.checks):
        recorded = check.inputs.relation
        route = relations.route(recorded.kind)
        if isinstance(route, Pending):
            incompatibilities.append(
                _incompatible(
                    index, check, "pending_kind", f"no relation implements {recorded.kind!r} yet"
                )
            )
            continue
        if isinstance(route, Unclassified):
            incompatibilities.append(
                _incompatible(
                    index,
                    check,
                    "missing_kind",
                    f"no supplied relation decides {recorded.kind!r}",
                )
            )
            continue
        if route.version != recorded.version:
            incompatibilities.append(
                _incompatible(
                    index,
                    check,
                    "version_mismatch",
                    f"the record was made with version {recorded.version!r}, "
                    f"but the supplied relation is version {route.version!r}",
                    route.version,
                )
            )
            continue
        rebuilt = _rebuild(index, check, route)
        if isinstance(rebuilt, Incompatibility):
            incompatibilities.append(rebuilt)
        else:
            prepared.append(rebuilt)
    if incompatibilities:
        raise ReplayCompatibilityError(incompatibilities)
    return tuple(prepared)


def replay(record: CheckRecord, *, relations: RelationRegistry) -> ReplayReport:
    """Recheck every property of `record` with `relations`, and compare with what was recorded.

    The record is first revalidated from its JSON form. Then every check is
    resolved and rebuilt before any is run: its kind must route to a
    supplied relation at the recorded version, its case schema must be the
    relation's, and its saved binding, declared domain, and cases must
    validate through the relation's models without change. If any check
    fails, `ReplayCompatibilityError` lists them all and nothing runs. The
    source digest of every relation is then computed (a `RelationDigestError`
    also stops replay before anything runs). An installed kind that cannot be
    routed raises its `EntryPointError` from `relations.route`, also before
    anything runs.

    Each check is then evaluated on its saved batch, with its saved binding
    and policy, through the evaluator `check` uses, under the installed
    relation's identity. A digest that differs from the recorded one, or a
    record without a digest, gives a `RelationDriftWarning` and the check
    still runs. The report lists each recomputed result next to the
    recorded outcome, refinement, and statistic, in record order.
    """

    saved = CheckRecord.model_validate_json(record.model_dump_json())
    prepared = _prepare(saved, relations)
    digests = {id(item.relation): relation_source_digest(item.relation) for item in prepared}

    entries: list[ReplayEntry] = []
    for item in prepared:
        recorded = item.check.inputs.relation
        current_digest = digests[id(item.relation)]
        if recorded.source_digest != current_digest:
            warnings.warn(
                RelationDriftWarning(
                    recorded.kind, recorded.version, recorded.source_digest, current_digest
                ),
                stacklevel=2,
            )
        inputs = BoundInputs(
            declaration=item.check.inputs.declaration,
            relation=RelationIdentity(
                kind=item.relation.kind,
                version=item.relation.version,
                source_digest=current_digest,
            ),
            binding=item.check.inputs.binding,
            case_schema=item.check.inputs.case_schema,
        )
        bound = _bound_from_parts(item.relation, inputs, item.binding)
        recomputed = bound.evaluate(item.batch, item.check.policy)
        entries.append(
            ReplayEntry(
                check_index=item.index,
                claim_id=item.check.inputs.declaration.claim_id,
                recorded_relation=recorded,
                current_digest=current_digest,
                recorded_outcome=item.check.outcome,
                recorded_refinement=item.check.refinement,
                recorded_statistic=item.check.statistic,
                recomputed=recomputed,
            )
        )
    return ReplayReport(entries=tuple(entries))
