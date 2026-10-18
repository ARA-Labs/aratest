"""`AraArtifact`: an ARA directory as the artifact claims are bound against.

`AraArtifact.load` reads `logic/claims.md`, `aratest/spec.yaml` (or an
override), and the evidence files the spec's map lists, once. Afterwards no
member reads the file system, so a claim bound against the artifact never
sees a file changed after loading.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Final

from pydantic import BaseModel

from aratest.ara.measurements import SkippedCells, read_measurements
from aratest.ara.spec import SpecError, SpecFile, SpecProblem, parse_spec
from aratest.claims import (
    Declaration,
    DomainData,
    FamilyBinding,
    MeasurementSet,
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


class AraArtifact:
    """An ARA directory, loaded once, as the artifact its claims are bound against.

    It is a `MeasuredArtifact` and a `DeclaringArtifact`: besides `revision`
    and `claim`, it has `measurements` and `declarations`. Each property of each declared claim
    is one `Declaration`; its domain is the property's keys as read, and
    routing and domain validation happen when it is bound.
    """

    __slots__ = (
        "_claims",
        "_declared",
        "_measurements",
        "_revision",
        "_skipped",
        "_source_format_version",
        "_spec",
    )

    _claims: dict[str, AraClaimText]
    _declared: frozenset[str]
    _measurements: MeasurementSet
    _revision: str
    _skipped: tuple[SkippedCells, ...]
    _source_format_version: int | None
    _spec: SpecFile

    def __init__(
        self,
        *,
        claims: tuple[AraClaimText, ...],
        declared: frozenset[str],
        spec: SpecFile,
        source_format_version: int | None,
        measurements: MeasurementSet,
        skipped: tuple[SkippedCells, ...],
        revision: str,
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
        }
        for name, value in values.items():
            object.__setattr__(self, name, value)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("an AraArtifact cannot be changed after loading")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("an AraArtifact cannot be changed after loading")

    @classmethod
    def load(cls, ara_dir: Path, *, spec_path: Path | None = None) -> AraArtifact:
        """Read the ARA at `ara_dir` with its spec, `aratest/spec.yaml` by default.

        `logic/claims.md` and the default spec must resolve inside the ARA
        directory. Only a missing default spec means "no spec": the artifact
        then declares nothing and lists every claim as undeclared. A
        `spec_path` override may lie outside the ARA, because the caller chose
        it, but must exist; evidence paths always resolve inside the ARA.

        Raise `SpecError` when the claims or the spec cannot be read, or when
        the spec declares claims `logic/claims.md` does not have (every such
        claim is listed). An `EvidenceMapError` from reading the evidence the
        spec maps propagates.
        """

        root = ara_dir.resolve()
        claims_bytes, claims = _read_claims(root)
        spec_bytes = _read_spec(root, spec_path)
        label = str(spec_path) if spec_path is not None else _SPEC_PATH
        spec = SpecFile.empty() if spec_bytes is None else parse_spec(spec_bytes, label)

        declared = tuple(claim.claim_id for claim in spec.claims)
        known = {claim.claim_id for claim in claims}
        unknown = sorted(set(declared) - known)
        if unknown:
            raise SpecError(
                tuple(
                    SpecProblem(
                        reason="unknown_claim",
                        detail=f"{label}: claim {claim_id!r} is not in {_CLAIMS_PATH}",
                        claim_ids=(claim_id,),
                    )
                    for claim_id in unknown
                )
            )

        read = read_measurements(root, spec.evidence, spec.labels)
        manifest = {
            "format": _REVISION_FORMAT,
            "claims": {_CLAIMS_PATH: hashlib.sha256(claims_bytes).hexdigest()},
            "spec": None if spec_bytes is None else hashlib.sha256(spec_bytes).hexdigest(),
            "evidence": dict(sorted(read.source_digests.items())),
        }
        return cls(
            claims=claims,
            declared=frozenset(declared),
            spec=spec,
            source_format_version=None if spec_bytes is None else spec.format_version,
            measurements=read.measurements,
            skipped=read.skipped,
            revision=f"sha256:{sha256_digest(canonical_json_bytes(manifest))}",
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
        """The spec as read, or an empty spec when the ARA has none."""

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
        """Every measurement the spec's evidence map reads, as loaded."""

        return self._measurements.model_copy(deep=True)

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

        return tuple(sorted(set(self._claims) - self._declared))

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
