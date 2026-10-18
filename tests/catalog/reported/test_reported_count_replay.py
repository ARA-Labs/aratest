"""Real installed count declarations bind, generate, save and replay without sources."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import yaml

from aratest.ara import AraArtifact
from aratest.catalog.reported import REPORTED_COUNT, ReportedCountCase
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


@pytest.mark.parametrize("numerator", [0, 2])
def test_installed_count_declaration_saves_original_counts_and_replays_after_source_deletion(
    numerator: int,
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        files = {
            "logic/claims.md": "# Claims\n\n## C01: No observed successes\n- **Statement**: Neither target has observed successes in 25 trials.\n- **Status**: supported\n- **Falsification criteria**: A target has a positive count.\n- **Proof**: [E01]\n- **Tags**: counts\n",
            "evidence/tables/results.md": f"# Results\n\n| Arm | A | B |\n|---|---|---|\n| Model | 0 / 25 | {numerator} / 25 |\n",
            "aratest/spec.yaml": yaml.safe_dump(
                {
                    "format_version": 7,
                    "evidence": {
                        "evidence/tables/results.md": {
                            "metric": {"name": "successes"},
                            "axes": {"Arm": "arm", "column": "target"},
                            "include_counts": True,
                        }
                    },
                    "claims": [
                        {
                            "claim_id": "C01",
                            "properties": [
                                {
                                    "kind": "reported_count",
                                    "members": [
                                        {
                                            "member_id": f"Model/{target}",
                                            "selector": {
                                                "metric": "successes",
                                                "at": {"arm": "Model", "target": target},
                                            },
                                            "denominator": 25,
                                        }
                                        for target in ("A", "B")
                                    ],
                                    "predicate": {"comparator": "eq", "target": 0},
                                }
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
        registry = RelationRegistry.default()
        bound = bind(declaration, artifact, case_model=ReportedCountCase, relations=registry)
        batch = ReportedEvidence(declaration, artifact, relations=registry).generate()
        result = check(bound, batch)
        assert batch.coverage.complete
        assert batch.coverage.expected == batch.coverage.obtained == 2
        assert result.outcome.tag == ("holds" if numerator == 0 else "violated")
        assert result.statistic is None
        saved_binding = result.record.checks[0].inputs.binding
        assert saved_binding.counts == artifact.measurements().counts
        assert not saved_binding.measurements
        assert tuple(case.value.count for case in batch.cases) == saved_binding.counts
        if isinstance(result.outcome, Violated):
            (witness,) = result.outcome.witnesses
            assert witness.case_id == batch.cases[1].case_id
            assert json.loads(witness.detail)["count"] == batch.cases[1].value.count.model_dump(
                mode="json"
            )
        subset = CaseBatch[ReportedCountCase](
            schema_ref=ReportedCountCase.case_schema,
            cases=batch.cases[1:],
            coverage=Coverage(expected=1, obtained=1, complete=True),
        )
        assert isinstance(check(bound, subset).outcome, Inconclusive)
    assert not root.exists()
    with TemporaryDirectory() as directory:
        path = Path(directory) / "count-record.json"
        save_record(result.record, path)
        restored = load_record(path)
    (entry,) = replay(restored, relations=registry).entries
    assert entry.matches
    assert not entry.drift
    assert entry.recomputed.record == result.record
    assert entry.recomputed.outcome == result.outcome


@pytest.mark.parametrize("problem", ["missing", "ambiguous", "denominator", "alias", "scalar"])
def test_generic_generation_keeps_unresolved_count_members_and_binding_refuses_them(
    problem: str,
) -> None:
    second_at = {"target": "B"}
    if problem == "missing":
        second_at = {"target": "missing"}
    elif problem == "ambiguous":
        second_at = {"arm": "Model"}
    elif problem == "alias":
        second_at = {"target": "A", "arm": "Model"}
    denominator = 24 if problem == "denominator" else 25
    second_cell = "0" if problem == "scalar" else "0 / 25"
    with TemporaryDirectory() as directory:
        root = Path(directory)
        files = {
            "logic/claims.md": "# Claims\n\n## C01: No observed successes\n- **Statement**: Neither target has observed successes in 25 trials.\n- **Status**: supported\n- **Falsification criteria**: A target has a positive count.\n- **Proof**: [E01]\n- **Tags**: counts\n",
            "evidence/tables/results.md": f"# Results\n\n| Arm | A | B |\n|---|---|---|\n| Model | 0 / 25 | {second_cell} |\n",
            "aratest/spec.yaml": yaml.safe_dump(
                {
                    "format_version": 7,
                    "evidence": {
                        "evidence/tables/results.md": {
                            "metric": {"name": "successes"},
                            "axes": {"Arm": "arm", "column": "target"},
                            "include_counts": True,
                        }
                    },
                    "claims": [
                        {
                            "claim_id": "C01",
                            "properties": [
                                {
                                    "kind": "reported_count",
                                    "members": [
                                        {
                                            "member_id": "first",
                                            "selector": {
                                                "metric": "successes",
                                                "at": {"target": "A"},
                                            },
                                            "denominator": 25,
                                        },
                                        {
                                            "member_id": "second",
                                            "selector": {"metric": "successes", "at": second_at},
                                            "denominator": denominator,
                                        },
                                    ],
                                    "predicate": {"comparator": "eq", "target": 0},
                                }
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
        registry = RelationRegistry([REPORTED_COUNT])
        with pytest.raises(BindingError):
            bind(declaration, artifact, case_model=ReportedCountCase, relations=registry)
        batch = ReportedEvidence(declaration, artifact, relations=registry).generate()
        assert not batch.coverage.complete
        assert batch.coverage.expected == 2
        assert batch.coverage.obtained == 1
        assert len(batch.coverage.reasons) == 1
        assert [case.value.member_id for case in batch.cases] == ["first"]
