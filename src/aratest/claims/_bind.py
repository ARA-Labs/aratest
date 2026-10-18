"""`bind` and `check`: route a declaration to its relation, snapshot its evidence, and check cases.

Binding runs nothing: it validates the declaration's domain, resolves the
evidence the relation reads, and snapshots it. Checking reads only the
bound claim and the cases, through the one evaluator in `_evaluate`.
"""

from __future__ import annotations

from typing import Any, final, overload

from pydantic import BaseModel, ValidationError

from aratest.claims._artifact import Artifact, UnknownClaim
from aratest.claims._binding import Binding
from aratest.claims._cases import CaseBatch, CaseModelMismatch, schema_ref_of
from aratest.claims._declaration import Declaration
from aratest.claims._evaluate import evaluate_bound
from aratest.claims._json import require_finite
from aratest.claims._outcomes import NoVerdict
from aratest.claims._policy import StatusPolicy
from aratest.claims._record import BoundInputs, RelationIdentity, SavedBinding
from aratest.claims._registry import (
    Pending,
    RelationContractError,
    RelationRegistry,
    Unclassified,
)
from aratest.claims._relation import Relation
from aratest.claims._result import ClaimResult
from aratest.claims._source_digest import relation_source_digest


class MissingEvidence(LookupError):
    """A relation's operand selects no evidence in the artifact.

    A relation's `bind` raises it; `bind` turns it into a `BindingError` with
    reason `missing_evidence`. Its message is the detail.
    """


class BindingError(Exception):
    """A declaration cannot be bound; `no_verdict` says why.

    The reason is `pending` or `unclassified` when no relation decides the
    declaration's kind, and `missing_evidence` when the relation found no
    evidence for an operand or the artifact has no such claim.
    """

    def __init__(self, declaration: Declaration, no_verdict: NoVerdict) -> None:
        super().__init__(
            f"cannot bind claim {declaration.claim_id!r} (kind {declaration.kind!r}): "
            f"{no_verdict.reason}: {no_verdict.detail}"
        )
        self.declaration = declaration
        self.no_verdict = no_verdict


class DeclarationError(ValueError):
    """A declaration's domain does not validate against its relation's domain model.

    The Pydantic `ValidationError` is chained as the cause.
    """

    def __init__(
        self, declaration: Declaration, domain_model: type[BaseModel], error: ValidationError
    ) -> None:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in problem['loc']) or '$'}: {problem['msg']}"
            for problem in error.errors()
        )
        super().__init__(
            f"the domain of claim {declaration.claim_id!r} (kind {declaration.kind!r}) "
            f"is not a valid {domain_model.__qualname__}: {problems}"
        )
        self.declaration = declaration
        self.domain_model = domain_model


@final
class BoundClaim[C: BaseModel]:
    """A declaration bound to its relation and evidence, ready to check batches of `C`.

    It holds the relation, its snapshotted binding, and the bound inputs:
    `inputs` is what a record holds, and the binding is the typed snapshot
    whose domain is the validated domain. Only `bind`, and replay through the
    same constructor, make bound claims: calling or subclassing the class
    raises `TypeError`, and `check` and `Accumulator.start` refuse any other
    object. `inputs` is read-only. `case_model` is a read-write member so
    that `C` is invariant: a claim bound for one case model cannot be
    checked against batches of another.
    """

    __slots__ = ("_binding", "_inputs", "_relation", "case_model")

    case_model: type[C]
    _inputs: BoundInputs
    _relation: Relation[Any, Any, Any]
    _binding: Binding[Any, Any]

    def __init__(self) -> None:
        raise TypeError("a BoundClaim is made by bind or replay, not by calling the class")

    def __init_subclass__(cls, **kwargs: object) -> None:
        raise TypeError("BoundClaim cannot be subclassed; bind and replay make bound claims")

    @property
    def inputs(self) -> BoundInputs:
        """The bound inputs a record holds."""

        return self._inputs

    def evaluate(self, batch: CaseBatch[C], policy: StatusPolicy) -> ClaimResult:
        """Check `batch` under `policy` through the one evaluator."""

        return evaluate_bound(self._relation, self._binding, self.inputs, batch, policy)


def _bound_from_parts(
    relation: Relation[Any, Any, Any], inputs: BoundInputs, binding: Binding[Any, Any]
) -> BoundClaim[Any]:
    """The only constructor of a bound claim.

    `binding` must already be validated as
    `Binding[relation.domain_model, relation.case_model]`, and `inputs` must
    hold its saved form. This never calls `Relation.bind` or reads an
    artifact: `bind` calls it after binding, and replay with parts
    rebuilt from a saved record.
    """

    # Build without `__init__`, which refuses every caller, so no public
    # constructor skips the checks `bind` and replay run before this.
    claim: BoundClaim[Any] = object.__new__(BoundClaim)
    claim.case_model = relation.case_model
    claim._inputs = inputs
    claim._relation = relation
    claim._binding = binding
    return claim


def _contract_error(relation: Relation[Any, Any, Any], problem: str) -> RelationContractError:
    return RelationContractError(
        f"relation {type(relation).__qualname__} (kind {relation.kind!r}) {problem}"
    )


def _require_binding(
    relation: Relation[Any, Any, Any],
    claim_id: str,
    revision: str,
    domain: BaseModel,
    returned: object,
) -> Binding[Any, Any]:
    """`returned` when it is the framework binding of `claim_id` at `revision` with `domain`."""

    if not isinstance(returned, Binding):
        raise _contract_error(
            relation, f"bound to {type(returned).__qualname__}, not a framework Binding"
        )
    undeclared = sorted(set(type(returned).model_fields) - set(Binding.model_fields))
    if undeclared or returned.model_extra:
        names = undeclared or sorted(returned.model_extra or {})
        raise _contract_error(
            relation,
            f"bound with fields {', '.join(names)} that a Binding does not declare "
            "and a record would drop",
        )
    if returned.claim_id != claim_id:
        raise _contract_error(
            relation, f"bound claim {returned.claim_id!r} when asked for {claim_id!r}"
        )
    if returned.revision != revision:
        raise _contract_error(
            relation,
            f"bound revision {returned.revision!r}, but the artifact was at {revision!r}",
        )
    if type(returned.domain) is not relation.domain_model or returned.domain != domain:
        raise _contract_error(relation, "bound a domain other than the validated declaration's")
    return returned


def _snapshot(
    relation: Relation[Any, Any, Any],
    case_model: type[BaseModel],
    binding: Binding[Any, Any],
) -> Binding[Any, Any]:
    """A detached copy of `binding`, validated through its JSON form.

    Raise `RelationContractError` when the binding holds non-finite numbers
    or data its JSON form does not restore.
    """

    # Parametrize by the runtime classes; mypy cannot follow a class held in
    # an attribute.
    domain_model = relation.domain_model
    snapshot_type: type[Binding[Any, Any]] = Binding[domain_model, case_model]  # type: ignore[valid-type]
    try:
        require_finite(binding.model_dump(mode="python", round_trip=True), "binding")
        snapshot = snapshot_type.model_validate_json(binding.model_dump_json(round_trip=True))
    except ValueError as err:
        raise _contract_error(
            relation, f"bound evidence that is not finite JSON data: {err}"
        ) from err
    changed = [
        field
        for field in Binding.model_fields
        if getattr(snapshot, field) != getattr(binding, field)
    ]
    if changed:
        raise _contract_error(
            relation, f"bound {', '.join(changed)} that a JSON round trip does not restore"
        )
    return snapshot


@overload
def bind[C: BaseModel](
    decl: Declaration,
    art: Artifact,
    *,
    case_model: type[C],
    relations: RelationRegistry | None = None,
) -> BoundClaim[C]: ...


@overload
def bind(
    decl: Declaration,
    art: Artifact,
    *,
    relations: RelationRegistry | None = None,
) -> BoundClaim[Any]: ...


def bind(
    decl: Declaration,
    art: Artifact,
    *,
    case_model: type[BaseModel] | None = None,
    relations: RelationRegistry | None = None,
) -> BoundClaim[Any]:
    """Bind `decl` to the relation its kind routes to, against `art`.

    Route the kind through `relations` (the installed relations by default),
    validate the domain with the relation's `domain_model`, require the
    relation's case model to be exactly `case_model` when one is given, and
    let the relation resolve its evidence. The binding it returns is
    snapshotted, so later changes to the artifact or to the caller's objects
    do not reach the bound claim. Binding runs nothing, and the artifact is
    not read again.

    Without `case_model`, the case model is the routed relation's, found at
    run time, and the claim is typed `BoundClaim[Any]`: mypy cannot tell the
    case type from the declaration's kind, so batches checked against it are
    not type-checked. Pass `case_model=` to get a `BoundClaim` of that case
    type, which mypy then matches against every batch. Omitting `case_model`
    and passing the relation's own give equal check results.

    The relation's source digest is computed once and recorded in the bound
    inputs' `RelationIdentity`, so every result and record of the claim
    carries it.

    Raise `BindingError` for a pending or unclassified kind or missing
    evidence, `RelationDigestError` when the relation has no importable
    source (a class defined in `__main__`, say), `DeclarationError` for an
    invalid domain, `CaseModelMismatch` for an explicit `case_model` other
    than the relation's, and `RelationContractError` when the relation
    returns something other than a faithful framework binding.
    """

    registry = relations if relations is not None else RelationRegistry.default()
    route = registry.route(decl.kind)
    if isinstance(route, Pending):
        raise BindingError(
            decl,
            NoVerdict(reason="pending", detail=f"no relation implements kind {decl.kind!r} yet"),
        )
    if isinstance(route, Unclassified):
        raise BindingError(
            decl,
            NoVerdict(
                reason="unclassified", detail=f"no relation is registered for kind {decl.kind!r}"
            ),
        )
    relation = route
    source_digest = relation_source_digest(relation)

    # Validate through JSON, so a typed and an untyped declaration bind
    # identically, strict domain models included.
    try:
        domain = relation.domain_model.model_validate_json(decl.domain.model_dump_json())
    except ValidationError as err:
        raise DeclarationError(decl, relation.domain_model, err) from err

    selected_model = relation.case_model if case_model is None else case_model
    if relation.case_model is not selected_model:
        raise CaseModelMismatch(relation.case_model, selected_model)
    case_schema = schema_ref_of(selected_model)

    revision = art.revision
    try:
        returned = relation.bind(decl.claim_id, domain, art)
    except (MissingEvidence, UnknownClaim) as err:
        raise BindingError(decl, NoVerdict(reason="missing_evidence", detail=str(err))) from err
    binding = _require_binding(relation, decl.claim_id, revision, domain, returned)
    if art.revision != revision:
        raise _contract_error(
            relation,
            f"bound while the artifact moved from revision {revision!r} to {art.revision!r}",
        )

    snapshot = _snapshot(relation, selected_model, binding)
    try:
        saved = SavedBinding.of(snapshot)
    except ValueError as err:
        raise _contract_error(relation, f"bound a domain that cannot be saved: {err}") from err
    inputs = BoundInputs(
        declaration=Declaration.model_validate_json(decl.model_dump_json()),
        relation=RelationIdentity(
            kind=relation.kind, version=relation.version, source_digest=source_digest
        ),
        binding=saved,
        case_schema=case_schema,
    )
    return _bound_from_parts(relation, inputs, snapshot)


def check[C: BaseModel](
    claim: BoundClaim[C],
    batch: CaseBatch[C],
    *,
    policy: StatusPolicy = StatusPolicy.DEFAULT,
) -> ClaimResult:
    """Check `batch` against `claim` under `policy`.

    The batch must have the bound case schema, and every case value exactly
    the relation's case model; otherwise `CaseSchemaMismatch` or
    `CaseModelMismatch` is raised before any relation code runs. An
    incomplete batch gives `NoVerdict` (`rejected_case` when the producer
    rejected cases, else `incomplete_coverage`) and an empty complete batch
    `NoVerdict` (`no_cases`), without observing any case: no batch passes by
    default. Otherwise each case is observed in batch order, the observations
    are folded, and the decision refined. The result's record holds every
    input needed to recheck it.

    `check` reads only the bound claim and the cases. It never generates
    cases, opens a session, starts a process, reads the artifact, or writes
    a file. Only claims made by `bind` are accepted, so every result has
    passed the framework's gate; any other object raises `TypeError`.
    """

    if type(claim) is not BoundClaim:
        raise TypeError(f"check accepts only claims made by bind, not {type(claim).__qualname__}")
    return claim.evaluate(batch, policy)
