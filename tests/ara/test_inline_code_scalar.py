"""Code-wrapped scalar projections preserve source evidence without aliases."""

from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import yaml

from aratest.ara import AraArtifact, EvidenceMap, Labels, read_measurements
from aratest.catalog.reported import (
    NUMERIC_CONSTRAINT,
    NumericBound,
    NumericCase,
    NumericDomain,
    NumericInputs,
    NumericMember,
    NumericSelector,
    NumericTerm,
)
from aratest.claims import Inconclusive, RelationRegistry, Violated, bind, check
from aratest.evidence import parse_cell
from aratest.generators import ReportedEvidence
from aratest.records import load_record, replay, save_record


@pytest.mark.parametrize(
    ("raw", "value", "precision", "approximate"),
    [
        ("`0.7500`", 0.75, 0.0001, False),
        ("**`\N{MINUS SIGN}1.20e-3`**", -0.0012, 0.00001, False),
        ("``61.0%``", 61.0, 0.1, False),
        ("`≈0.7500`", 0.75, 0.0001, True),
        ("≈`0.7500`", 0.75, 0.0001, True),
    ],
)
def test_inline_scalar_replaces_primary_and_keeps_original_source(
    raw: str, value: float, precision: float, approximate: bool
) -> None:
    path = "evidence/tables/reference.md"
    text = f"| Quantity | Value |\n|---|---|\n| Reference | {raw} |\n"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "ordinary"},
                "projections": [
                    {
                        "where": {"Quantity": "Reference", "column": "Value"},
                        "metric": "score",
                        "at": {"arm": "official"},
                        "source": {"kind": "inline_code_scalar"},
                    }
                ],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text(text, encoding="utf-8")
        ordinary = read_measurements(
            root, EvidenceMap.model_validate({path: {"metric": {"name": "ordinary"}}}), Labels()
        )
        result = read_measurements(root, evidence, Labels())
        assert target.read_bytes() == text.encode("utf-8")
    assert parse_cell(raw).value is None
    assert ordinary.measurements.measurements == ()
    assert ordinary.skipped[0].count == 1
    (measurement,) = result.measurements.measurements
    assert (measurement.metric, measurement.at) == ("score", {"arm": "official"})
    assert (measurement.value, measurement.precision, measurement.approximate) == (
        value,
        precision,
        approximate,
    )
    assert (measurement.source.raw, measurement.source.line) == (raw, 3)
    assert result.skipped[0].count == 0
    assert result.source_digests[path] == hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("raw", ["`0.75`", "`≈0.75`"])
def test_inline_scalar_source_survives_check_and_replay_and_approximation_abstains(
    raw: str,
) -> None:
    domain = NumericDomain(
        unit="score",
        members=(
            NumericMember(
                member_id="official score",
                left=NumericTerm(
                    operation="value",
                    operands=(
                        NumericInputs(
                            subject=NumericSelector(metric="score", at={"arm": "official"})
                        ),
                    ),
                ),
            ),
        ),
        predicate=NumericBound(comparator="le", threshold=0.5),
    )
    registry = RelationRegistry([NUMERIC_CONSTRAINT])
    with TemporaryDirectory() as directory:
        root = Path(directory)
        files = {
            "logic/claims.md": "# Claims\n\n## C01: Official score\n- **Statement**: The official score is at most one half.\n- **Status**: supported\n- **Falsification criteria**: The official score exceeds one half.\n- **Proof**: [E01]\n- **Tags**: numeric\n",
            "evidence/tables/reference.md": f"| Quantity | Value |\n|---|---|\n| Reference | {raw} |\n",
            "aratest/spec.yaml": yaml.safe_dump(
                {
                    "format_version": 7,
                    "evidence": {
                        "evidence/tables/reference.md": {
                            "metric": {"name": "ordinary"},
                            "projections": [
                                {
                                    "where": {"Quantity": "Reference"},
                                    "metric": "score",
                                    "at": {"arm": "official"},
                                    "source": {"kind": "inline_code_scalar"},
                                }
                            ],
                        }
                    },
                    "claims": [
                        {
                            "claim_id": "C01",
                            "properties": [
                                {"kind": "numeric_constraint", **domain.model_dump(mode="json")}
                            ],
                        }
                    ],
                }
            ),
        }
        for relative, text in files.items():
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        artifact = AraArtifact.load(root)
        (declaration,) = artifact.declarations()
        bound = bind(declaration, artifact, case_model=NumericCase, relations=registry)
        batch = ReportedEvidence(declaration, artifact, relations=registry).generate()
        result = check(bound, batch)
        (measurement,) = NUMERIC_CONSTRAINT.bind("C01", domain, artifact).measurements
        assert (measurement.source.raw, measurement.source.line) == (raw, 3)
        assert measurement.precision == 0.01
        assert isinstance(result.outcome, Inconclusive if "≈" in raw else Violated)
    with TemporaryDirectory() as directory:
        path = Path(directory) / "record.json"
        save_record(result.record, path)
        restored = load_record(path)
    (entry,) = replay(restored, relations=registry).entries
    assert entry.matches and not entry.drift
    assert entry.recomputed.record == result.record
    assert entry.recomputed.outcome == result.outcome
