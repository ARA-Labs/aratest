"""`AraArtifact`: an ARA directory as the artifact claims are bound against.

`AraArtifact.load` reads `logic/claims.md`, `aratest/spec.yaml` (or an
override), and the evidence files the spec's map lists, once. Afterwards no
member reads the file system, so a claim bound against the artifact never
sees a file changed after loading.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import BaseModel, JsonValue

from aratest.ara.measurements import (
    EvidenceMapError,
    EvidenceProblem,
    SkippedCells,
    UnreadableEntry,
    read_available_measurements,
)
from aratest.ara.spec import (
    PartialSpec,
    SpecError,
    SpecFile,
    SpecProblem,
    parse_partial_spec,
    parse_spec,
)
from aratest.claims import (
    Declaration,
    DomainData,
    FamilyBinding,
    MeasuredArtifact,
    Measurement,
    MeasurementSet,
    MissingEvidence,
    ObservedCount,
    UnknownClaim,
)
from aratest.claims._text import NonEmptyText
from aratest.parser import parse_claims_md
from aratest.persistence import canonical_json_bytes, sha256_digest

_CLAIMS_PATH: Final[str] = "logic/claims.md"
_SPEC_PATH: Final[str] = "aratest/spec.yaml"
_REVISION_FORMAT: Final[int] = 1


class AraClaimText(BaseModel, frozen=True, extra="forbid"):
    """One claim of `logic/claims.md`: its ID, statement, and stated conditions."""

    claim_id: NonEmptyText
    statement: str
    conditions: str | None = None


def _contained(root: Path, relative: str) -> Path | str:
    """`root / relative` resolved, or why it may not be read: it must stay inside `root`."""

    try:
        resolved = (root / relative).resolve()
    except (OSError, RuntimeError) as err:
        return f"{relative}: cannot be resolved: {err}"
    if not resolved.is_relative_to(root):
        return f"{relative}: resolves outside the ARA directory"
    return resolved


def _read_claims(root: Path) -> tuple[bytes, tuple[AraClaimText, ...]]:
    path = _contained(root, _CLAIMS_PATH)
    if isinstance(path, str):
        raise SpecError((SpecProblem(reason="claims_unreadable", detail=path),))
    try:
        data = path.read_bytes()
        claims = parse_claims_md(data.decode("utf-8"))
    except (OSError, ValueError) as err:
        raise SpecError(
            (SpecProblem(reason="claims_unreadable", detail=f"{_CLAIMS_PATH}: {err}"),)
        ) from err
    return data, tuple(
        AraClaimText(claim_id=claim.id, statement=claim.statement, conditions=claim.conditions)
        for claim in claims
    )


def _read_spec(root: Path, spec_path: Path | None) -> bytes | None:
    """The bytes of the effective spec file, or `None` when the ARA has no default spec."""

    if spec_path is None:
        default = root / _SPEC_PATH
        if not default.exists() and not default.is_symlink():
            return None
        path = _contained(root, _SPEC_PATH)
        if isinstance(path, str):
            raise SpecError((SpecProblem(reason="invalid_file", detail=path),))
    else:
        path = spec_path
    if not path.is_file():
        raise SpecError(
            (SpecProblem(reason="invalid_file", detail=f"{path}: spec must be a regular file"),)
        )
    try:
        return path.read_bytes()
    except OSError as err:
        raise SpecError(
            (SpecProblem(reason="invalid_file", detail=f"{path}: {err.strerror or err}"),)
        ) from err


def _strings(value: JsonValue) -> Iterator[str]:
    """Every string in `value`, mapping keys included."""

    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item)


def _unreadable_evidence(entries: tuple[UnreadableEntry, ...]) -> MissingEvidence:
    details = "; ".join(
        f"{problem.path}: {problem.reason}: {problem.detail}"
        for entry in entries
        for problem in entry.problems
    )
    return MissingEvidence(
        f"the property may need evidence whose evidence map entry is invalid: {details}"
    )


@dataclass(frozen=True, slots=True)
class _PropertyView:
    """An `AraArtifact` as one property sees it: `measurements` raises when `blocked` is not empty."""

    artifact: AraArtifact
    available: MeasurementSet
    blocked: tuple[UnreadableEntry, ...]

    @property
    def revision(self) -> str:
        return self.artifact.revision

    def claim(self, claim_id: str) -> AraClaimText:
        return self.artifact.claim(claim_id)

    def measurements(self) -> MeasurementSet:
        if self.blocked:
            raise _unreadable_evidence(self.blocked)
        return self.available.model_copy(deep=True)


class AraArtifact:
    """An ARA directory, loaded once, as the artifact its claims are bound against.

    It is a `MeasuredArtifact` and a `DeclaringArtifact`: besides `revision`
    and `claim`, it has `measurements` and `declarations`. Each property of each declared claim
    is one `Declaration`; its domain is the property's keys as read, and
    routing and domain validation happen when it is bound.
    """

    __slots__ = (
        "_claim_problems",
        "_claims",
        "_declared",
        "_measurements",
        "_revision",
        "_skipped",
        "_source_format_version",
        "_spec",
        "_unreadable",
    )

    _claims: dict[str, AraClaimText]
    _claim_problems: tuple[SpecProblem, ...]
    _declared: tuple[str, ...]
    _measurements: MeasurementSet
    _revision: str
    _skipped: tuple[SkippedCells, ...]
    _source_format_version: int | None
    _spec: SpecFile
    _unreadable: tuple[UnreadableEntry, ...]

    def __init__(
        self,
        *,
        claims: tuple[AraClaimText, ...],
        declared: tuple[str, ...],
        spec: SpecFile,
        source_format_version: int | None,
        measurements: MeasurementSet,
        skipped: tuple[SkippedCells, ...],
        revision: str,
        claim_problems: tuple[SpecProblem, ...] = (),
        unreadable: tuple[UnreadableEntry, ...] = (),
    ) -> None:
        """Hold already-loaded parts; use `AraArtifact.load` to read an ARA."""

        values: dict[str, object] = {
            "_claims": {claim.claim_id: claim for claim in claims},
            "_declared": declared,
            "_spec": spec,
            "_source_format_version": source_format_version,
            "_measurements": measurements,
            "_skipped": skipped,
            "_revision": revision,
            "_claim_problems": claim_problems,
            "_unreadable": unreadable,
        }
        for name, value in values.items():
            object.__setattr__(self, name, value)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("an AraArtifact cannot be changed after loading")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("an AraArtifact cannot be changed after loading")

    @classmethod
    def load(
        cls, ara_dir: Path, *, spec_path: Path | None = None, isolate_problems: bool = False
    ) -> AraArtifact:
        """Read the ARA at `ara_dir` with its spec, `aratest/spec.yaml` by default.

        `logic/claims.md` and the default spec must resolve inside the ARA
        directory. Only a missing default spec means "no spec": the artifact
        then declares nothing and lists every claim as undeclared. A
        `spec_path` override may lie outside the ARA, because the caller chose
        it, but must exist; evidence paths always resolve inside the ARA.

        Raise `SpecError` when the claims or the spec cannot be read, or when
        the spec declares claims `logic/claims.md` does not have (every such
        claim is listed), and `EvidenceMapError` when the evidence the spec
        maps does not read cleanly.

        With `isolate_problems`, a problem that concerns particular claims or
        one evidence file does not stop the load. An invalid `claims` item,
        or one for a claim `logic/claims.md` does not have, declares nothing
        and is listed in `claim_problems`. An evidence file with problems
        supplies nothing and is listed in `evidence_problems`; `measurements`
        then raises, and each property reads its evidence through
        `for_property`. Every other problem still raises `SpecError`.
        """

        root = ara_dir.resolve()
        claims_bytes, claims = _read_claims(root)
        spec_bytes = _read_spec(root, spec_path)
        label = str(spec_path) if spec_path is not None else _SPEC_PATH
        if spec_bytes is None:
            partial = PartialSpec(SpecFile.empty(), (), ())
        elif isolate_problems:
            partial = parse_partial_spec(spec_bytes, label)
        else:
            parsed = parse_spec(spec_bytes, label)
            partial = PartialSpec(parsed, tuple(claim.claim_id for claim in parsed.claims), ())

        known = {claim.claim_id for claim in claims}
        unknown = tuple(
            SpecProblem(
                reason="unknown_claim",
                detail=f"{label}: claim {claim_id!r} is not in {_CLAIMS_PATH}",
                claim_ids=(claim_id,),
            )
            for claim_id in sorted(set(partial.claim_ids) - known)
        )
        if unknown and not isolate_problems:
            raise SpecError(unknown)
        spec = partial.spec
        if unknown:
            spec = spec.model_copy(
                update={"claims": tuple(c for c in spec.claims if c.claim_id in known)}
            )

        read, unreadable = read_available_measurements(root, spec.evidence, spec.labels)
        if unreadable and not isolate_problems:
            raise EvidenceMapError(
                tuple(problem for entry in unreadable for problem in entry.problems)
            )
        manifest = {
            "format": _REVISION_FORMAT,
            "claims": {_CLAIMS_PATH: hashlib.sha256(claims_bytes).hexdigest()},
            "spec": None if spec_bytes is None else hashlib.sha256(spec_bytes).hexdigest(),
            "evidence": dict(sorted(read.source_digests.items())),
        }
        return cls(
            claims=claims,
            declared=partial.claim_ids,
            spec=spec,
            source_format_version=None if spec_bytes is None else spec.format_version,
            measurements=read.measurements,
            skipped=read.skipped,
            revision=f"sha256:{sha256_digest(canonical_json_bytes(manifest))}",
            claim_problems=(*partial.problems, *unknown),
            unreadable=unreadable,
        )

    @property
    def revision(self) -> str:
        """A digest of exactly what was loaded: claims, spec, and the evidence read.

        An external spec override counts, so changing it changes the
        revision.
        """

        return self._revision

    @property
    def spec(self) -> SpecFile:
        """The spec as read, or an empty spec when the ARA has none.

        It leaves out the claims in `claim_problems`.
        """

        return self._spec

    @property
    def source_format_version(self) -> int | None:
        """The format version of the spec file read, or `None` when there was none."""

        return self._source_format_version

    def claim(self, claim_id: str) -> AraClaimText:
        """The claim with `claim_id`; raise `UnknownClaim` when `logic/claims.md` has none."""

        found = self._claims.get(claim_id)
        if found is None:
            raise UnknownClaim(claim_id)
        return found

    def measurements(self) -> MeasurementSet:
        """Every measurement the spec's evidence map reads, as loaded.

        Raise `MissingEvidence` when there are `evidence_problems`: the set is
        then incomplete, and only `for_property` knows who may read it.
        """

        if self._unreadable:
            raise _unreadable_evidence(self._unreadable)
        return self._measurements.model_copy(deep=True)

    def for_property(self, declaration: Declaration) -> MeasuredArtifact:
        """This artifact as the property `declaration` may read it.

        Without `evidence_problems` it is this artifact. Otherwise its
        `measurements` gives the numbers of the files that read cleanly when
        no invalid entry can matter to the property, and raises
        `MissingEvidence` when one can. An entry can matter when the domain
        holds, anywhere, the name of a metric the entry could supply. Leaving
        such a file out could decide the property wrongly: it could hold the
        best baseline, or a second value that makes an operand ambiguous.
        A string that the readable files use only as a coordinate value does
        not count as a metric. A domain that names no metric of the readable
        files says nothing about what the property needs, so every invalid
        entry can matter to it.
        """

        if not self._unreadable:
            return self
        readable: set[str] = set()
        coordinates: set[str] = set()
        reported: tuple[Measurement | ObservedCount, ...] = (
            *self._measurements.measurements,
            *self._measurements.counts,
        )
        for item in reported:
            readable.add(item.metric)
            coordinates.update(item.at.values())
        # A method or dataset the domain selects is often a value in the
        # invalid file too, but it is not a metric there.
        named = set(_strings(declaration.domain.model_dump(mode="json")))
        named -= coordinates - readable
        blocked = tuple(
            entry
            for entry in self._unreadable
            if entry.metrics is None or named & entry.metrics or not named & readable
        )
        return _PropertyView(self, self._measurements, blocked)

    def declarations(self) -> tuple[Declaration, ...]:
        """One declaration per property, in claim then property order.

        Each declaration carries its claim's provenance, or `None`.
        """

        return tuple(
            Declaration(
                claim_id=claim.claim_id,
                kind=prop.kind,
                domain=DomainData(prop.domain),
                provenance=claim.provenance,
            )
            for claim in self._spec.claims
            for prop in claim.properties
        )

    def undeclared_claims(self) -> tuple[str, ...]:
        """The claims of `logic/claims.md` the spec file does not list, sorted."""

        return tuple(sorted(set(self._claims) - set(self._declared)))

    def declared_claims(self) -> tuple[str, ...]:
        """The claims the spec file lists, in file order, those in `claim_problems` included."""

        return self._declared

    @property
    def claim_problems(self) -> tuple[SpecProblem, ...]:
        """Why claims the spec file lists declare nothing; each problem names its claim.

        Always empty unless the artifact was loaded with `isolate_problems`.
        """

        return self._claim_problems

    @property
    def evidence_problems(self) -> tuple[EvidenceProblem, ...]:
        """Every problem of the evidence files that supply no measurement, by path.

        Always empty unless the artifact was loaded with `isolate_problems`.
        """

        return tuple(problem for entry in self._unreadable for problem in entry.problems)

    def family_bindings(self, claim_id: str) -> tuple[FamilyBinding, ...]:
        """The family bindings the spec declares for `claim_id`, in file order.

        Raise `UnknownClaim` when `logic/claims.md` has no such claim.
        """

        self.claim(claim_id)
        return tuple(
            binding
            for claim in self._spec.claims
            if claim.claim_id == claim_id
            for binding in claim.families
        )

    def skipped_cells(self) -> tuple[SkippedCells, ...]:
        """Per evidence file read, how many digit-bearing cells carry no readable number."""

        return self._skipped
