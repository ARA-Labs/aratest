"""Real artifacts bind, generate, check and replay with all numeric source leaves."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import pytest
import yaml

from aratest.ara import AraArtifact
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
from aratest.claims import (
    BindingError,
    CaseBatch,
    Coverage,
    Inconclusive,
    RelationRegistry,
    Violated,
    bind,
    check,
)
from aratest.generators import ReportedEvidence
from aratest.records import load_record, replay, save_record


@pytest.mark.parametrize("operation", ["difference", "distance", "ratio"])
def test_source_carrying_arithmetic_witnesses_save_and_replay_after_source_deletion(
    operation: Literal["difference", "distance", "ratio"],
) -> None:
    domain = NumericDomain(
        unit="reported scale",
        members=(
            NumericMember(
                member_id="mean change",
                left=NumericTerm(
                    operation=operation,
                    reduction="mean",
                    operands=tuple(
                        NumericInputs(
                            subject=NumericSelector(
                                metric="score", at={"method": "Subject", "dataset": dataset}
                            ),
                            reference=NumericSelector(
                                metric="score", at={"method": "Reference", "dataset": dataset}
                            ),
                        )
                        for dataset in ("A", "B")
                    ),
                ),
            ),
        ),
        predicate=NumericBound(comparator="le", threshold=1),
    )
    registry = RelationRegistry([NUMERIC_CONSTRAINT])
    with TemporaryDirectory() as directory:
        root = Path(directory)
        files = {
            "logic/claims.md": "# Claims\n\n## C01: Mean change\n- **Statement**: The mean change is at most one.\n- **Status**: supported\n- **Falsification criteria**: The mean exceeds one.\n- **Proof**: [E01]\n- **Tags**: numeric\n",
            "evidence/tables/results.md": "# Results\n\n| Method | A | B |\n|---|---|---|\n| Subject | 3.00 ± 0.20 | 8.00 |\n| Reference | 1.00 | 2.00 |\n",
            "aratest/spec.yaml": yaml.safe_dump(
                {
                    "format_version": 7,
                    "evidence": {
                        "evidence/tables/results.md": {
                            "metric": {"name": "score"},
                            "axes": {"Method": "method", "column": "dataset"},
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
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        artifact = AraArtifact.load(root)
        (declaration,) = artifact.declarations()
        bound = bind(declaration, artifact, case_model=NumericCase, relations=registry)
        batch = ReportedEvidence(declaration, artifact, relations=registry).generate()
        result = check(bound, batch)
        binding = NUMERIC_CONSTRAINT.bind("C01", domain, artifact)
        assert len(binding.measurements) == 4
        assert batch.coverage.complete
        assert isinstance(result.outcome, Violated)
        (witness,) = result.outcome.witnesses
        assert witness.case_id == batch.cases[0].case_id
        detail = json.loads(witness.detail)
        primitives = detail["left"]["primitives"]
        assert len(primitives) == 2
        for primitive, group in zip(primitives, batch.cases[0].value.left, strict=True):
            assert primitive["inputs"] == group.model_dump(mode="json")
            assert primitive["subject_interval"] is not None
            assert primitive["reference_interval"] is not None
            low, high = primitive["interval"]
            assert Fraction(low) <= Fraction(high)
            if operation == "ratio":
                assert len(primitive["endpoint_quotients"]) == 4
            else:
                assert primitive["difference_interval"] is not None
        assert primitives[0]["inputs"]["subject"]["spread"] is not None
        low, high = detail["left"]["interval"]
        assert Fraction(low) > 1
        assert Fraction(high) >= Fraction(low)
        assert result.statistic is None
    assert not root.exists()
    with TemporaryDirectory() as directory:
        path = Path(directory) / "record.json"
        save_record(result.record, path)
        restored = load_record(path)
    (entry,) = replay(restored, relations=registry).entries
    assert entry.matches
    assert not entry.drift
    assert entry.recomputed.record == result.record
    assert entry.recomputed.outcome == result.outcome


@pytest.mark.parametrize("threshold", [0.0, 100.0])
def test_false_complete_subset_batch_never_decides_a_fifteen_member_minimum(
    threshold: float,
) -> None:
    domain = NumericDomain(
        unit="score",
        min_pass=8,
        members=tuple(
            NumericMember(
                member_id=str(index),
                left=NumericTerm(
                    operation="value",
                    operands=(
                        NumericInputs(
                            subject=NumericSelector(
                                metric="score", at={"method": "Model", "dataset": str(index)}
                            )
                        ),
                    ),
                ),
            )
            for index in range(15)
        ),
        predicate=NumericBound(comparator="gt", threshold=threshold),
    )
    registry = RelationRegistry([NUMERIC_CONSTRAINT])
    with TemporaryDirectory() as directory:
        root = Path(directory)
        files = {
            "logic/claims.md": "# Claims\n\n## C01: Majority\n- **Statement**: At least eight of fifteen scores exceed the threshold.\n- **Status**: supported\n- **Falsification criteria**: Fewer than eight pass.\n- **Proof**: [E01]\n- **Tags**: numeric\n",
            "evidence/tables/results.md": "# Results\n\n| Method | "
            + " | ".join(str(index) for index in range(15))
            + " |\n|---|"
            + "---|" * 15
            + "\n| Model | "
            + " | ".join("2.00" for _ in range(15))
            + " |\n",
            "aratest/spec.yaml": yaml.safe_dump(
                {
                    "format_version": 7,
                    "evidence": {
                        "evidence/tables/results.md": {
                            "metric": {"name": "score"},
                            "axes": {"Method": "method", "column": "dataset"},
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
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        artifact = AraArtifact.load(root)
        (declaration,) = artifact.declarations()
        bound = bind(declaration, artifact, case_model=NumericCase, relations=registry)
        resolution = NUMERIC_CONSTRAINT.resolve(domain, artifact.measurements())
        subset = CaseBatch[NumericCase](
            schema_ref=NumericCase.case_schema,
            cases=resolution.cases[:8],
            coverage=Coverage(expected=8, obtained=8, complete=True),
        )
        result = check(bound, subset)
        assert isinstance(result.outcome, Inconclusive)
        full = ReportedEvidence(declaration, artifact, relations=registry).generate()
        assert check(bound, full).outcome.tag == ("holds" if threshold == 0 else "violated")


def test_missing_mean_contributor_prevents_binding_and_generation_preserves_population() -> None:
    domain = NumericDomain(
        unit="score",
        members=(
            NumericMember(
                member_id="mean",
                left=NumericTerm(
                    operation="value",
                    reduction="mean",
                    operands=tuple(
                        NumericInputs(
                            subject=NumericSelector(
                                metric="score", at={"method": "Model", "dataset": dataset}
                            )
                        )
                        for dataset in ("A", "missing")
                    ),
                ),
            ),
            NumericMember(
                member_id="observed",
                left=NumericTerm(
                    operation="value",
                    operands=(
                        NumericInputs(
                            subject=NumericSelector(
                                metric="score", at={"method": "Model", "dataset": "A"}
                            )
                        ),
                    ),
                ),
            ),
        ),
        min_pass=1,
        predicate=NumericBound(comparator="gt", threshold=0),
    )
    registry = RelationRegistry([NUMERIC_CONSTRAINT])
    with TemporaryDirectory() as directory:
        root = Path(directory)
        files = {
            "logic/claims.md": "# Claims\n\n## C01: Mean score\n- **Statement**: The mean exceeds zero.\n- **Status**: supported\n- **Falsification criteria**: The mean does not exceed zero.\n- **Proof**: [E01]\n- **Tags**: numeric\n",
            "evidence/tables/results.md": "# Results\n\n| Method | A |\n|---|---|\n| Model | 2.00 |\n",
            "aratest/spec.yaml": yaml.safe_dump(
                {
                    "format_version": 7,
                    "evidence": {
                        "evidence/tables/results.md": {
                            "metric": {"name": "score"},
                            "axes": {"Method": "method", "column": "dataset"},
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
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        artifact = AraArtifact.load(root)
        (declaration,) = artifact.declarations()
        with pytest.raises(BindingError):
            bind(declaration, artifact, case_model=NumericCase, relations=registry)
        batch = ReportedEvidence(declaration, artifact, relations=registry).generate()
        assert not batch.coverage.complete
        assert batch.coverage.expected == 2
        assert batch.coverage.obtained == 1
        assert batch.cases[0].value.member_id == "observed"
