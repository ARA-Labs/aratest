"""Read relation domains and catalog family schemas without running checks."""

from typing import Annotated

import typer
from pydantic import BaseModel, JsonValue

from aratest.catalog.families import (
    CONFIG_SUBSTITUTION,
    NULL_CALIBRATION,
    ORDER_PERMUTATION,
    SEED_RESAMPLING,
)
from aratest.claims import (
    Pending,
    RelationRegistry,
    SchemaRef,
    Unclassified,
    is_reported_relation,
    schema_ref_of,
)
from aratest.cli._authoring import authoring_errors
from aratest.experiments import ExperimentFamily


class RelationSchema(BaseModel, frozen=True, extra="forbid"):
    """The parameters and cases of one installed relation."""

    kind: str
    version: str
    domain_schema: dict[str, JsonValue]
    case_schema: SchemaRef
    case_json_schema: dict[str, JsonValue]
    reported_evidence: bool


class FamilySchema(BaseModel, frozen=True, extra="forbid"):
    """A built-in family and the installed relations accepting its case model."""

    family: ExperimentFamily
    case_json_schema: dict[str, JsonValue]
    compatible_kinds: tuple[str, ...]


class CatalogOutput(BaseModel, frozen=True, extra="forbid"):
    relations: tuple[RelationSchema, ...]
    families: tuple[FamilySchema, ...]


def catalog_command(
    kind: Annotated[
        str | None, typer.Option("--kind", help="Show the domain and cases of only this relation.")
    ] = None,
) -> None:
    """Print installed relation schemas and built-in experiment families as JSON."""

    with authoring_errors():
        registry = RelationRegistry.default()
        relations: list[RelationSchema] = []
        case_models: dict[str, type[BaseModel]] = {}
        for name in (kind,) if kind is not None else registry.names():
            route = registry.route(name)
            if isinstance(route, Pending | Unclassified):
                raise ValueError(f"no installed relation for kind {name!r}")
            case_models[name] = route.case_model
            relations.append(
                RelationSchema(
                    kind=route.kind,
                    version=route.version,
                    domain_schema=route.domain_model.model_json_schema(),
                    case_schema=schema_ref_of(route.case_model),
                    case_json_schema=route.case_model.model_json_schema(),
                    reported_evidence=is_reported_relation(route),
                )
            )
        families = tuple(
            FamilySchema(
                family=family,
                case_json_schema=family.case_model.model_json_schema(),
                compatible_kinds=tuple(
                    name for name, model in case_models.items() if model is family.case_model
                ),
            )
            for family in (
                CONFIG_SUBSTITUTION,
                NULL_CALIBRATION,
                ORDER_PERMUTATION,
                SEED_RESAMPLING,
            )
        )
        typer.echo(
            CatalogOutput(relations=tuple(relations), families=families).model_dump_json(indent=2)
        )
