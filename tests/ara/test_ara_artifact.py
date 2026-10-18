"""`AraArtifact.load` reads an ARA's claims, spec, and evidence once, as one snapshot.

Every test writes a real ARA into its own temporary directory.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from aratest.ara import AraArtifact, EvidenceMapError, SpecError
from aratest.claims import (
    Declaration,
    DomainData,
    FamilyBinding,
    Provenance,
    UnknownClaim,
)

_TABLE = """# Table 1

| Method | CIFAR | SVHN |
|---|---|---|
| Ours | 80.1 | 90.3 |
| Base | 75.0 | 91.0 |
"""


def _claims_md(claim_ids: Iterable[str], conditions: str | None = None) -> str:
    lines = ["# Claims", ""]
    for claim_id in claim_ids:
        lines += [
            f"## {claim_id}: claim {claim_id}",
            f"- **Statement**: The statement of {claim_id}.",
        ]
        if conditions is not None:
            lines.append(f"- **Conditions**: {conditions}")
        lines += [
            "- **Status**: supported",
            "- **Falsification criteria**: The comparison fails.",
            "- **Proof**: [E01]",
            "- **Tags**: comparison",
            "",
        ]
    return "\n".join(lines)


def _write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def _spec(claims: list[dict[str, JsonValue]], evidence: dict[str, JsonValue] | None = None) -> str:
    return yaml.safe_dump({"format_version": 7, "evidence": evidence or {}, "claims": claims})


def _property(kind: str = "consistency", **domain: JsonValue) -> dict[str, JsonValue]:
    return {"kind": kind, **domain}


_CLAIM_IDS = st.lists(
    st.integers(min_value=1, max_value=30).map(lambda number: f"C{number:02d}"),
    unique=True,
    max_size=6,
)


@given(present=_CLAIM_IDS, declared=_CLAIM_IDS)
def test_undeclared_claims_are_the_sorted_difference_and_unknown_claims_fail_together(
    present: list[str], declared: list[str]
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        _write(
            root,
            {
                "logic/claims.md": _claims_md(present),
                "aratest/spec.yaml": _spec(
                    [{"claim_id": claim_id, "properties": [_property()]} for claim_id in declared]
                ),
            },
        )
        unknown = sorted(set(declared) - set(present))
        if unknown:
            with pytest.raises(SpecError) as caught:
                AraArtifact.load(root)
            assert [problem.reason for problem in caught.value.problems] == ["unknown_claim"] * len(
                unknown
            )
            assert [problem.claim_ids for problem in caught.value.problems] == [
                (claim_id,) for claim_id in unknown
            ]
            return
        artifact = AraArtifact.load(root)

    assert artifact.undeclared_claims() == tuple(sorted(set(present) - set(declared)))
    assert [declaration.claim_id for declaration in artifact.declarations()] == declared


@pytest.mark.parametrize("spec_text", [None, _spec([])])
def test_an_ara_without_declarations_lists_every_claim_as_undeclared(
    spec_text: str | None,
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        _write(root, {"logic/claims.md": _claims_md(["C02", "C01"])})
        if spec_text is not None:
            _write(root, {"aratest/spec.yaml": spec_text})
        artifact = AraArtifact.load(root)

    assert artifact.declarations() == ()
    assert artifact.undeclared_claims() == ("C01", "C02")
    assert artifact.measurements().measurements == ()
    assert artifact.source_format_version == (None if spec_text is None else 7)


def test_each_property_is_one_declaration_with_its_claims_provenance() -> None:
    first = _property(metric="AN", treatment={"method": "Ours"}, domain={"opaque": [1, 2.5]})
    second = _property("best_baseline_consistency", metric="AN", over="dataset")
    third = _property("ordering", values=["a", "b"])
    families = [{"family_id": "seed_resampling", "version": "1", "params": {"n_seeds": 3}}]
    with TemporaryDirectory() as directory:
        root = Path(directory)
        _write(
            root,
            {
                "logic/claims.md": _claims_md(["C01", "C02", "C03"], conditions="On CIFAR."),
                "aratest/spec.yaml": _spec(
                    [
                        {
                            "claim_id": "C02",
                            "properties": [first, second],
                            "provenance": {"author": "annotator", "model": "m-1"},
                            "families": families,
                        },
                        {"claim_id": "C01", "properties": [third]},
                    ]
                ),
            },
        )
        artifact = AraArtifact.load(root)

    provenance = Provenance(author="annotator", model="m-1")
    expected = [
        Declaration.model_validate(
            {"claim_id": claim_id, "kind": prop["kind"], "domain": domain, "provenance": source}
        )
        for claim_id, prop, source in [
            ("C02", first, provenance),
            ("C02", second, provenance),
            ("C01", third, None),
        ]
        for domain in [{key: value for key, value in prop.items() if key != "kind"}]
    ]
    assert list(artifact.declarations()) == expected
    assert artifact.undeclared_claims() == ("C03",)
    assert artifact.family_bindings("C02") == (
        FamilyBinding(family_id="seed_resampling", version="1", params={"n_seeds": 3}),
    )
    assert artifact.family_bindings("C03") == ()
    claim = artifact.claim("C02")
    assert (claim.claim_id, claim.statement, claim.conditions) == (
        "C02",
        "The statement of C02.",
        "On CIFAR.",
    )
    for lookup in (artifact.claim, artifact.family_bindings):
        with pytest.raises(UnknownClaim):
            lookup("C99")


def test_measurements_come_from_the_specs_evidence_map() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        _write(
            root,
            {
                "logic/claims.md": _claims_md(["C01"]),
                "evidence/tables/main.md": _TABLE,
                "aratest/spec.yaml": _spec(
                    [], {"evidence/tables/main.md": {"metric": {"name": "Accuracy"}}}
                ),
            },
        )
        artifact = AraArtifact.load(root)

    values = {
        (measurement.metric, measurement.at["Method"], measurement.at["column"]): measurement.value
        for measurement in artifact.measurements().measurements
    }
    assert values == {
        ("Accuracy", "Ours", "CIFAR"): 80.1,
        ("Accuracy", "Ours", "SVHN"): 90.3,
        ("Accuracy", "Base", "CIFAR"): 75.0,
        ("Accuracy", "Base", "SVHN"): 91.0,
    }


def test_a_missing_evidence_file_fails_the_load() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        _write(
            root,
            {
                "logic/claims.md": _claims_md(["C01"]),
                "aratest/spec.yaml": _spec(
                    [], {"evidence/tables/absent.md": {"metric": {"name": "Accuracy"}}}
                ),
            },
        )
        with pytest.raises(EvidenceMapError):
            AraArtifact.load(root)


def test_inputs_must_stay_inside_the_ara_unless_the_caller_overrides_the_spec() -> None:
    with TemporaryDirectory() as directory:
        outside = Path(directory) / "outside"
        root = Path(directory) / "ara"
        _write(outside, {"spec.yaml": _spec([]), "claims.md": _claims_md(["C01"])})
        _write(root, {"logic/claims.md": _claims_md(["C01"])})
        (root / "aratest").mkdir()
        (root / "aratest" / "spec.yaml").symlink_to(outside / "spec.yaml")
        with pytest.raises(SpecError) as escaping_spec:
            AraArtifact.load(root)
        with pytest.raises(SpecError) as missing_override:
            AraArtifact.load(root, spec_path=outside / "absent.yaml")
        overridden = AraArtifact.load(root, spec_path=outside / "spec.yaml")
        (root / "logic" / "claims.md").unlink()
        (root / "logic" / "claims.md").symlink_to(outside / "claims.md")
        with pytest.raises(SpecError) as escaping_claims:
            AraArtifact.load(root, spec_path=outside / "spec.yaml")

    assert [problem.reason for problem in escaping_spec.value.problems] == ["invalid_file"]
    assert [problem.reason for problem in missing_override.value.problems] == ["invalid_file"]
    assert overridden.undeclared_claims() == ("C01",)
    assert [problem.reason for problem in escaping_claims.value.problems] == ["claims_unreadable"]


@pytest.mark.parametrize("claims_text", [None, "## C01: a claim\n- **Statement**: only this\n"])
def test_missing_or_malformed_claims_are_unreadable(claims_text: str | None) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        if claims_text is not None:
            _write(root, {"logic/claims.md": claims_text})
        with pytest.raises(SpecError) as caught:
            AraArtifact.load(root)

    assert [problem.reason for problem in caught.value.problems] == ["claims_unreadable"]


def test_the_revision_covers_exactly_what_was_read() -> None:
    evidence = {"evidence/tables/main.md": {"metric": {"name": "Accuracy"}}}
    declared = [{"claim_id": "C01", "properties": [_property(metric="Accuracy")]}]
    with TemporaryDirectory() as directory:
        root = Path(directory) / "ara"
        override = Path(directory) / "override.yaml"
        _write(
            root,
            {
                "logic/claims.md": _claims_md(["C01"]),
                "evidence/tables/main.md": _TABLE,
                "evidence/tables/unread.md": _TABLE,
            },
        )
        _write(override.parent, {override.name: _spec(declared, evidence)})
        first = AraArtifact.load(root, spec_path=override)
        before = (first.revision, first.declarations(), first.measurements())

        _write(root, {"evidence/tables/unread.md": _TABLE.replace("80.1", "10.0")})
        unread_changed = AraArtifact.load(root, spec_path=override)
        _write(root, {"evidence/tables/main.md": _TABLE.replace("80.1", "10.0")})
        evidence_changed = AraArtifact.load(root, spec_path=override)
        _write(
            override.parent,
            {override.name: _spec([{**declared[0], "provenance": {"author": "b"}}], evidence)},
        )
        override_changed = AraArtifact.load(root, spec_path=override)

    assert unread_changed.revision == first.revision
    assert evidence_changed.revision != first.revision
    assert override_changed.revision not in {first.revision, evidence_changed.revision}
    assert (first.revision, first.declarations(), first.measurements()) == before
    assert [m.value for m in evidence_changed.measurements().measurements] != [
        m.value for m in first.measurements().measurements
    ]


def test_changing_returned_values_does_not_change_the_artifact() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        _write(
            root,
            {
                "logic/claims.md": _claims_md(["C01"]),
                "evidence/tables/main.md": _TABLE,
                "aratest/spec.yaml": _spec(
                    [{"claim_id": "C01", "properties": [_property(metric="Accuracy")]}],
                    {"evidence/tables/main.md": {"metric": {"name": "Accuracy"}}},
                ),
            },
        )
        artifact = AraArtifact.load(root)
    declarations = artifact.declarations()
    measurements = artifact.measurements()

    domain = declarations[0].domain
    at = measurements.measurements[0].at
    assert isinstance(domain, DomainData)
    assert isinstance(at, dict)
    domain.root["metric"] = "changed"
    at["Method"] = "changed"

    assert artifact.declarations()[0].domain.model_dump()["metric"] == "Accuracy"
    assert artifact.measurements().measurements[0].at["Method"] == "Ours"
