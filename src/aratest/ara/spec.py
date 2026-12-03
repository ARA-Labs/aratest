"""The `aratest/spec.yaml` model at format version 7, and the spec file loader.

A v7 file holds the evidence map and labels that turn the ARA's evidence files
into measurements, and per claim the properties that test it. On disk a
property is one flat mapping: `kind` routes it to a relation, and every other
key is the relation's domain. In memory a `PropertySpec` keeps the two apart,
so a domain key literally named `domain` is ordinary relation data.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import yaml
from pydantic import BaseModel, Field, JsonValue, ValidationError, model_validator
from pydantic_core import PydanticCustomError

from aratest._yaml import load_unique_yaml
from aratest.ara.evidence_map import EvidenceMap, Labels
from aratest.claims import FamilyBinding, Provenance
from aratest.claims._json import FiniteJsonObject
from aratest.claims._text import NonEmptyText

SPEC_FORMAT_VERSION: Final[int] = 7
"""The format version `SpecFile` models."""

_KIND_KEY: Final[str] = "kind"
_DUPLICATE_CLAIMS_ERROR: Final[str] = "duplicate_claim_ids"


class PropertySpec(BaseModel, frozen=True, extra="forbid"):
    """One property of one claim: the relation `kind` and its domain.

    On disk the domain's keys sit beside `kind` in one flat mapping;
    `SpecFile.from_document` and `SpecFile.to_document` convert between the
    two forms. A domain key `kind` is rejected: it would collide with the
    routing key on disk.
    """

    kind: NonEmptyText
    domain: FiniteJsonObject

    @model_validator(mode="after")
    def _no_kind_in_domain(self) -> PropertySpec:
        if _KIND_KEY in self.domain:
            raise ValueError(
                f"a property domain cannot hold a {_KIND_KEY!r} key: on disk it is the routing key"
            )
        return self


class ClaimSpec(BaseModel, frozen=True, extra="forbid"):
    """How one claim of `logic/claims.md` is tested.

    Every property must hold. A claim with nothing checkable is left out of
    the file rather than listed with no properties.
    """

    claim_id: NonEmptyText
    properties: tuple[PropertySpec, ...] = Field(min_length=1)
    provenance: Provenance | None = None
    families: tuple[FamilyBinding, ...] = ()


def _repeated(claim_ids: Iterable[str]) -> tuple[str, ...]:
    """The claim IDs that occur more than once, sorted."""

    counts = Counter(claim_ids)
    return tuple(sorted(claim_id for claim_id, count in counts.items() if count > 1))


class SpecFile(BaseModel, frozen=True, extra="forbid"):
    """`aratest/spec.yaml` at format version 7."""

    format_version: Literal[7]
    evidence: EvidenceMap
    labels: Labels = Field(default_factory=Labels)
    claims: tuple[ClaimSpec, ...] = ()

    @model_validator(mode="after")
    def _unique_claims(self) -> SpecFile:
        duplicates = list(_repeated(claim.claim_id for claim in self.claims))
        if duplicates:
            raise PydanticCustomError(
                _DUPLICATE_CLAIMS_ERROR,
                "claim IDs are listed more than once: {claim_ids}",
                {"claim_ids": duplicates},
            )
        return self

    @classmethod
    def empty(cls) -> SpecFile:
        """A v7 spec that maps no evidence and declares nothing."""

        return cls(format_version=7, evidence=EvidenceMap({}))

    @classmethod
    def from_document(cls, document: object) -> SpecFile:
        """Validate a parsed v7 document, whose properties are flat mappings.

        Raise `ValidationError` when the document is not a valid v7 file.
        """

        return cls.model_validate(_properties_from_disk(document))

    def to_document(self) -> dict[str, JsonValue]:
        """This spec as the JSON data of its on-disk form, with flat properties."""

        document = self.model_dump(mode="json", exclude_defaults=True)
        document["format_version"] = self.format_version
        document["evidence"] = self.evidence.model_dump(mode="json")
        document["claims"] = [
            {
                **claim.model_dump(mode="json", exclude_defaults=True),
                "properties": [{_KIND_KEY: prop.kind, **prop.domain} for prop in claim.properties],
            }
            for claim in self.claims
        ]
        return document


def _properties_from_disk(document: object) -> object:
    """`document` with each flat property mapping split into `kind` and `domain`.

    Anything not shaped like a v7 document is returned unchanged for
    validation to reject.
    """

    if not isinstance(document, Mapping):
        return document
    claims = document.get("claims")
    if not isinstance(claims, list):
        return document
    return {**document, "claims": [_claim_from_disk(claim) for claim in claims]}


def _claim_from_disk(claim: object) -> object:
    properties = claim.get("properties") if isinstance(claim, Mapping) else None
    if not isinstance(claim, Mapping) or not isinstance(properties, list):
        return claim
    return {**claim, "properties": [_property_from_disk(prop) for prop in properties]}


def _property_from_disk(prop: object) -> object:
    if not isinstance(prop, Mapping):
        return prop
    split: dict[object, object] = {
        "domain": {key: value for key, value in prop.items() if key != _KIND_KEY}
    }
    if _KIND_KEY in prop:
        split[_KIND_KEY] = prop[_KIND_KEY]
    return split


SpecErrorReason = Literal[
    "unsupported_version", "invalid_file", "unknown_claim", "claims_unreadable"
]
"""Why a spec file or the ARA it declares claims of could not be loaded."""


class SpecProblem(BaseModel, frozen=True, extra="forbid"):
    """One reason a spec could not be loaded.

    `claim_ids` names the offending claims, sorted, when the problem is about
    particular claims. `detail` is for the researcher.
    """

    reason: SpecErrorReason
    detail: str
    claim_ids: tuple[str, ...] = ()


class SpecError(ValueError):
    """A spec could not be loaded; `problems` lists every problem found, sorted."""

    def __init__(self, problems: tuple[SpecProblem, ...]) -> None:
        self.problems: tuple[SpecProblem, ...] = tuple(
            sorted(
                problems, key=lambda problem: (problem.reason, problem.claim_ids, problem.detail)
            )
        )
        lines = "\n".join(f"- {problem.reason}: {problem.detail}" for problem in self.problems)
        super().__init__(f"{len(self.problems)} spec problem(s):\n{lines}")


def _validation_problems(
    source: str, error: ValidationError, prefix: tuple[str | int, ...] = ()
) -> tuple[SpecProblem, ...]:
    problems: list[SpecProblem] = []
    for item in error.errors():
        location = ".".join(str(part) for part in (*prefix, *item["loc"])) or "$"
        context = item.get("ctx") or {}
        claim_ids = context.get("claim_ids", ()) if item["type"] == _DUPLICATE_CLAIMS_ERROR else ()
        problems.append(
            SpecProblem(
                reason="invalid_file",
                detail=f"{source}: {location}: {item['msg']}",
                claim_ids=tuple(sorted(str(claim_id) for claim_id in claim_ids)),
            )
        )
    return tuple(problems)


def _parse_document(data: bytes, source: str) -> Mapping[object, object]:
    """The YAML mapping `data` holds, once it is known to be at format version 7.

    Raise `SpecError` (`invalid_file` or `unsupported_version`) otherwise.
    """

    try:
        document = load_unique_yaml(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as err:
        raise SpecError((SpecProblem(reason="invalid_file", detail=f"{source}: {err}"),)) from err
    if not isinstance(document, Mapping):
        raise SpecError(
            (
                SpecProblem(
                    reason="invalid_file",
                    detail=f"{source}: the document is {type(document).__name__}, not a mapping",
                ),
            )
        )
    version = document.get("format_version")
    if type(version) is not int:
        raise SpecError(
            (
                SpecProblem(
                    reason="invalid_file",
                    detail=f"{source}: format_version is {version!r}, not an integer",
                ),
            )
        )
    if version != SPEC_FORMAT_VERSION:
        raise SpecError(
            (
                SpecProblem(
                    reason="unsupported_version",
                    detail=f"{source}: format_version {version} is not {SPEC_FORMAT_VERSION}",
                ),
            )
        )
    return document


def _validate_document(document: object, source: str) -> SpecFile:
    try:
        return SpecFile.from_document(document)
    except ValidationError as err:
        raise SpecError(_validation_problems(source, err)) from err


def parse_spec(data: bytes, source: str) -> SpecFile:
    """Parse the bytes of a spec file; `source` names it in problems.

    The document must be at format version 7, an actual integer.

    Raise `SpecError` (`invalid_file` or `unsupported_version`) otherwise.
    """

    return _validate_document(_parse_document(data, source), source)


class _ClaimKey(BaseModel, frozen=True, extra="ignore"):
    """The claim ID of a `claims` item, whatever else the item holds."""

    claim_id: NonEmptyText


@dataclass(frozen=True, slots=True)
class PartialSpec:
    """A spec file whose invalid `claims` items are set aside.

    `spec` holds the valid items only. `claim_ids` are the IDs of every item,
    in file order, and `problems` says what is wrong with the items left out.
    """

    spec: SpecFile
    claim_ids: tuple[str, ...]
    problems: tuple[SpecProblem, ...]


def parse_partial_spec(data: bytes, source: str) -> PartialSpec:
    """Parse a spec file as `parse_spec` does, but set an invalid `claims` item aside.

    Only an item whose claim ID can be read is set aside, as a whole: its
    valid properties are not kept. Everything else that `parse_spec` refuses,
    a claim listed twice included, raises `SpecError`.
    """

    document = _parse_document(data, source)
    items = document.get("claims")
    if not isinstance(items, list):
        spec = _validate_document(document, source)
        return PartialSpec(spec, tuple(claim.claim_id for claim in spec.claims), ())

    claim_ids: list[str] = []
    valid: list[object] = []
    problems: list[SpecProblem] = []
    for index, item in enumerate(items):
        try:
            claim_id = _ClaimKey.model_validate(item).claim_id
        except ValidationError as err:
            raise SpecError(_validation_problems(source, err, ("claims", index))) from err
        claim_ids.append(claim_id)
        try:
            ClaimSpec.model_validate(_claim_from_disk(item))
        except ValidationError as err:
            problems.extend(
                problem.model_copy(update={"claim_ids": (claim_id,)})
                for problem in _validation_problems(source, err, ("claims", index))
            )
        else:
            valid.append(item)
    duplicates = _repeated(claim_ids)
    if duplicates:
        raise SpecError(
            (
                SpecProblem(
                    reason="invalid_file",
                    detail=f"{source}: claim IDs are listed more than once: {duplicates}",
                    claim_ids=duplicates,
                ),
            )
        )
    spec = _validate_document({**document, "claims": valid}, source)
    return PartialSpec(spec, tuple(claim_ids), tuple(problems))


def load_spec(path: Path) -> SpecFile:
    """Read and parse the spec file at `path` (see `parse_spec`).

    A missing or unreadable file is an `invalid_file` problem.
    """

    try:
        data = path.read_bytes()
    except OSError as err:
        raise SpecError(
            (SpecProblem(reason="invalid_file", detail=f"{path}: {err.strerror or err}"),)
        ) from err
    return parse_spec(data, str(path))
