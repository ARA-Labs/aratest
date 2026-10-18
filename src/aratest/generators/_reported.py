"""`ReportedEvidence`: the one generator of reported cases.

It builds its batch directly from the artifact's `MeasurementSet` through the
routed relation's `resolve`: one case per declared position, with coverage
naming every operand that did not resolve. There is no strategy draw and no
enumeration stream; an incomplete batch reaches `check`'s gate and gives a
`NoVerdict`, never a pass.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ValidationError

from aratest.claims import (
    Case,
    CaseBatch,
    Coverage,
    Declaration,
    DeclarationError,
    MeasuredArtifact,
    Pending,
    RelationRegistry,
    ReportedProblem,
    ReportedRelation,
    ReportedResolution,
    Unclassified,
    is_reported_relation,
    schema_ref_of,
)


class NotReportedKind(TypeError):
    """A declaration's kind does not route to a reported relation.

    `kind` is the declaration's kind; `routed` names what it routed to.
    """

    def __init__(self, kind: str, routed: str) -> None:
        super().__init__(
            f"kind {kind!r} routes to {routed}, not to a relation that "
            "resolves reported measurements"
        )
        self.kind = kind
        self.routed = routed


class ReportedEvidence:
    """Produce the reported cases of one declaration from one artifact.

    Construction stores its inputs and does no work. Each `generate()` call
    routes the declaration's kind through `relations` (the installed
    relations by default), validates the domain, and resolves it against
    `artifact.measurements()`.
    """

    def __init__(
        self,
        declaration: Declaration,
        artifact: MeasuredArtifact,
        *,
        relations: RelationRegistry | None = None,
    ) -> None:
        self._declaration = declaration
        self._artifact = artifact
        self._relations = relations

    @property
    def case_model(self) -> type[BaseModel]:
        """Route the exact case model on access, without resolving measurements."""

        return self._route().case_model

    def _route(self) -> ReportedRelation[Any, Any]:
        registry = self._relations if self._relations is not None else RelationRegistry.default()
        route = registry.route(self._declaration.kind)
        if isinstance(route, Pending | Unclassified):
            raise NotReportedKind(self._declaration.kind, type(route).__name__)
        if not is_reported_relation(route):
            raise NotReportedKind(self._declaration.kind, f"relation {type(route).__qualname__}")
        return route

    def generate(self) -> CaseBatch[Any]:
        """One case per declared position whose operands resolve, with complete coverage only when all do.

        Raise `NotReportedKind` when the kind routes to anything but a
        reported relation, and `DeclarationError` when the domain does not
        validate.
        """

        declaration = self._declaration
        route = self._route()
        case_model = route.case_model
        schema = schema_ref_of(case_model)
        try:
            domain = route.domain_model.model_validate_json(declaration.domain.model_dump_json())
        except ValidationError as err:
            raise DeclarationError(declaration, route.domain_model, err) from err
        resolution = route.resolve(domain, self._artifact.measurements())
        _validate_resolution(resolution, case_model)
        # Preserve the routed class in Pydantic's runtime generic, rather than
        # coercing numeric cases into the historical pair representation.
        batch_type: type[CaseBatch[Any]] = CaseBatch[case_model]  # type: ignore[valid-type]
        return batch_type(
            schema_ref=schema,
            cases=resolution.cases,
            coverage=Coverage(
                expected=resolution.expected,
                obtained=len(resolution.cases),
                complete=not resolution.problems,
                reasons=tuple(problem.detail for problem in resolution.problems),
            ),
        )


def _validate_resolution(resolution: object, case_model: type[BaseModel]) -> None:
    """Reject malformed resolver results before Pydantic can coerce their cases."""

    if not isinstance(resolution, ReportedResolution):
        raise TypeError("reported resolver must return cases, expected, and problems")
    if type(resolution.expected) is not int or resolution.expected < 0:
        raise TypeError("reported resolution expected must be a nonnegative integer")
    if not isinstance(resolution.cases, tuple):
        raise TypeError("reported resolution cases must be a tuple")
    if not isinstance(resolution.problems, tuple):
        raise TypeError("reported resolution problems must be a tuple")
    for case in resolution.cases:
        if not isinstance(case, Case) or type(case.value) is not case_model:
            raise TypeError(
                f"reported resolution cases must contain exact {case_model.__qualname__} values"
            )
    for problem in resolution.problems:
        if not isinstance(problem, ReportedProblem) or not isinstance(problem.detail, str):
            raise TypeError("reported resolution problems must expose a string detail")
