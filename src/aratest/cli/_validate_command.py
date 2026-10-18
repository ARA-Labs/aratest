"""Validate declarations and family bindings without evaluating any verdict."""

import json
from pathlib import Path
from typing import Annotated

import typer
from pydantic import BaseModel, ValidationError

from aratest.ara import AraArtifact, SkippedCells, SpecCheckProblem, check_spec
from aratest.claims import Pending, RelationRegistry, SchemaRef, Unclassified, schema_ref_of
from aratest.cli import _exit
from aratest.cli._authoring import authoring_errors
from aratest.experiments import FamilyRegistry, FamilyVersionMismatch, UnknownFamily


class FamilyCheck(BaseModel, frozen=True, extra="forbid"):
    """Case-compatible properties and binding errors for one declared family."""

    claim_id: str
    family_index: int
    family_id: str
    version: str
    case_schema: SchemaRef | None = None
    compatible_properties: tuple[int, ...] = ()
    bindable_properties: tuple[int, ...] = ()
    error: str | None = None


class ValidationOutput(BaseModel, frozen=True, extra="forbid"):
    ara: str
    source_format_version: int
    valid: bool
    property_count: int
    property_problems: tuple[SpecCheckProblem, ...]
    families: tuple[FamilyCheck, ...]
    undeclared_claims: tuple[str, ...]
    skipped_cells: tuple[SkippedCells, ...]


def _families(
    artifact: AraArtifact,
    relations: RelationRegistry,
    problems: tuple[SpecCheckProblem, ...],
) -> tuple[FamilyCheck, ...]:
    registry = FamilyRegistry.default()
    failed = {(problem.claim_id, problem.property_index) for problem in problems}
    checks: list[FamilyCheck] = []
    for claim in artifact.spec.claims:
        models: dict[int, type[BaseModel]] = {}
        for index, prop in enumerate(claim.properties):
            route = relations.route(prop.kind)
            if not isinstance(route, Pending | Unclassified):
                models[index] = route.case_model
        for index, binding in enumerate(claim.families):
            item = FamilyCheck(
                claim_id=claim.claim_id,
                family_index=index,
                family_id=binding.family_id,
                version=binding.version,
            )
            try:
                family = registry.get(binding.family_id, binding.version)
                family.params_model.model_validate_json(json.dumps(binding.params))
            except (UnknownFamily, FamilyVersionMismatch, ValidationError) as err:
                checks.append(item.model_copy(update={"error": str(err)}))
                continue
            compatible = tuple(i for i, model in models.items() if model is family.case_model)
            bindable = tuple(i for i in compatible if (claim.claim_id, i) not in failed)
            checks.append(
                FamilyCheck(
                    claim_id=claim.claim_id,
                    family_index=index,
                    family_id=binding.family_id,
                    version=binding.version,
                    case_schema=schema_ref_of(family.case_model),
                    compatible_properties=compatible,
                    bindable_properties=bindable,
                    error=None if bindable else "no compatible, bindable property",
                )
            )
    return tuple(checks)


def validate_command(
    ara_dir: Annotated[
        Path,
        typer.Argument(exists=True, file_okay=False, help="The ARA whose spec should bind."),
    ],
    spec: Annotated[
        Path | None, typer.Option("--spec", help="Read this spec instead of aratest/spec.yaml.")
    ] = None,
) -> None:
    """Print spec loading and binding diagnostics as JSON, without generating cases or verdicts."""

    with authoring_errors():
        artifact = AraArtifact.load(ara_dir, spec_path=spec)
        version = artifact.source_format_version
        if version is None:
            raise ValueError(f"{ara_dir}: no aratest/spec.yaml; supply a spec to validate")
        relations = RelationRegistry.default()
        problems = check_spec(artifact, relations=relations)
        families = _families(artifact, relations, problems)
        valid = not problems and all(item.error is None for item in families)
        output = ValidationOutput(
            ara=str(ara_dir),
            source_format_version=version,
            valid=valid,
            property_count=sum(len(claim.properties) for claim in artifact.spec.claims),
            property_problems=problems,
            families=families,
            undeclared_claims=artifact.undeclared_claims(),
            skipped_cells=artifact.skipped_cells(),
        )
        typer.echo(output.model_dump_json(indent=2))
        raise typer.Exit(_exit.OK if valid else _exit.USAGE)
