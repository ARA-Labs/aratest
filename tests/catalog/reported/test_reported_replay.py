"""Reported claims check, save, and replay from their saved inputs alone.

These are the core integration checks of the staged API on actual catalog
relations: `ReportedEvidence` generators composed with `one_of`, `bind`
against a real `AraArtifact`, `check`, `save_record`/`load_record`, and
`replay` after the ARA directory is gone. Relations come from an explicit
registry, so no test depends on installed entry-point metadata.
"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, ClassVar

import pytest
import yaml
from pydantic import BaseModel, JsonValue

from aratest.ara import AraArtifact
from aratest.catalog.reported import (
    BEST_BASELINE_CONSISTENCY,
    COMPARATIVE,
    COMPOUND_CONSISTENCY,
    CONSISTENCY,
    CellPair,
)
from aratest.claims import (
    CaseModelMismatch,
    CheckRecord,
    ClaimResult,
    Holds,
    Inconclusive,
    RelationRegistry,
    SchemaRef,
    Violated,
    bind,
    check,
    relation_source_digest,
)
from aratest.generators import ReportedEvidence, one_of
from aratest.records import (
    RelationDriftWarning,
    ReplayCompatibilityError,
    load_record,
    merge_records,
    replay,
    save_record,
)

_REGISTRY = RelationRegistry(
    [CONSISTENCY, COMPARATIVE, COMPOUND_CONSISTENCY, BEST_BASELINE_CONSISTENCY]
)

_CLAIMS = """# Claims

## C01: Ours beats Base
- **Statement**: Ours beats Base across all datasets.
- **Status**: supported
- **Falsification criteria**: Base wins somewhere.
- **Proof**: [E01]
- **Tags**: comparison
"""


def _table(rows: dict[str, list[str]]) -> str:
    lines = ["# Results", "", "| Method | A | B | C | ID |", "|---|---|---|---|---|"]
    lines += [f"| {method} | {' | '.join(cells)} |" for method, cells in rows.items()]
    return "\n".join(lines) + "\n"


_TABLES = {
    "R18": {"Ours": ["80.1", "81.0", "60.0", "79.0"], "Base": ["70.0", "71.0", "72.0", "80.0"]},
    "R50": {"Ours": ["82.0", "83.0", "61.0", "80.1"], "Base": ["70.0", "79.0", "72.0", "80.0"]},
}

_PROPERTIES: dict[str, dict[str, JsonValue]] = {
    "consistency": {
        "kind": "consistency",
        "treatment": {"method": "Ours"},
        "baseline": {"method": "Base"},
        "where": {"backbone": "R18"},
        "over": "dataset",
        "in_scope": ["A", "B"],
    },
    "comparative": {
        "kind": "comparative",
        "subject": {"method": "Ours"},
        "reference": {"method": "Base"},
        "where": {"backbone": "R50"},
        "over": "dataset",
        "in_scope": ["A", "B"],
        "widen": ["C"],
    },
    "compound_consistency": {
        "kind": "compound_consistency",
        "treatment": {"method": "Ours"},
        "baseline": {"method": "Base"},
        "group": "backbone",
        "groups": ["R18", "R50"],
        "over": "dataset",
        "in_scope": ["A", "B"],
        "id_value": "ID",
        "id_comparator": "ge",
        "id_tolerance": 0.5,
    },
    "best_baseline_consistency": {
        "kind": "best_baseline_consistency",
        "treatment": {"method": "Ours"},
        "baseline_axis": "method",
        "group": "backbone",
        "groups": ["R18", "R50"],
        "over": "dataset",
        "in_scope": ["A", "B", "C"],
        "group_overrides": {"R50": {"in_scope": ["A", "B"]}},
    },
}

# Outcome tag, refinement label, and witness positions of each property on `_TABLES`.
_EXPECTED: dict[str, tuple[str, str, list[list[list[str]]]]] = {
    "consistency": ("holds", "holds", []),
    "comparative": ("violated", "over_claim", [[["dataset", "C"]]]),
    "compound_consistency": (
        "violated",
        "weakened",
        [[["backbone", "R18"], ["dataset", "ID"]]],
    ),
    "best_baseline_consistency": (
        "violated",
        "inconsistency",
        [[["backbone", "R18"], ["dataset", "C"], ["method", "Base"]]],
    ),
}


def _load(root: Path, kinds: list[str]) -> AraArtifact:
    evidence = {
        f"evidence/tables/{backbone}.md": {
            "metric": {"name": "acc"},
            "axes": {"Method": "method", "column": "dataset"},
            "at": {"backbone": backbone},
        }
        for backbone in _TABLES
    }
    properties = [{"metric": "acc", "comparator": "gt", **_PROPERTIES[kind]} for kind in kinds]
    files = {
        "logic/claims.md": _CLAIMS,
        "aratest/spec.yaml": yaml.safe_dump(
            {
                "format_version": 7,
                "evidence": evidence,
                "claims": [{"claim_id": "C01", "properties": properties}],
            }
        ),
        **{f"evidence/tables/{name}.md": _table(rows) for name, rows in _TABLES.items()},
    }
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return AraArtifact.load(root)


def _checked(kinds: list[str]) -> list[ClaimResult]:
    """Each property bound and checked against an ARA that is deleted before returning."""

    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), kinds)
        declarations = artifact.declarations()
    return [
        check(
            bind(declaration, artifact, case_model=CellPair, relations=_REGISTRY),
            ReportedEvidence(declaration, artifact, relations=_REGISTRY).generate(),
        )
        for declaration in declarations
    ]


def _summary(result: ClaimResult) -> tuple[str, str | None, list[Any]]:
    witnesses = (
        [json.loads(witness.case_id) for witness in result.outcome.witnesses]
        if isinstance(result.outcome, Violated)
        else []
    )
    label = None if result.refinement is None else result.refinement.label
    return result.outcome.tag, label, witnesses


@pytest.mark.parametrize("kind", sorted(_PROPERTIES))
def test_a_checked_claim_replays_to_the_same_result_from_its_saved_record(kind: str) -> None:
    (result,) = _checked([kind])
    with TemporaryDirectory() as directory:
        path = Path(directory) / "record.json"
        save_record(result.record, path)
        loaded = load_record(path)

    (entry,) = replay(loaded, relations=_REGISTRY).entries

    assert _summary(result) == _EXPECTED[kind]
    assert entry.matches
    assert not entry.drift
    assert (entry.recomputed.outcome, entry.recomputed.refinement, entry.recomputed.statistic) == (
        result.outcome,
        result.refinement,
        result.statistic,
    )
    assert entry.recomputed.record == result.record


def test_a_binding_snapshots_exactly_the_measurements_its_cases_compare() -> None:
    (result,) = _checked(["best_baseline_consistency"])
    (saved,) = result.record.checks

    compared = [
        side
        for case in saved.batch.typed(CellPair).cases
        for side in (case.value.subject, case.value.reference)
    ]
    assert {json.dumps(m.model_dump(mode="json"), sort_keys=True) for m in compared} == {
        json.dumps(m.model_dump(mode="json"), sort_keys=True)
        for m in saved.inputs.binding.measurements
    }


def test_merged_records_replay_in_order_and_select_the_violated_checks() -> None:
    kinds = sorted(_PROPERTIES)
    results = _checked(kinds)

    report = replay(merge_records(*(result.record for result in results)), relations=_REGISTRY)

    assert [entry.recomputed.outcome.tag for entry in report.entries] == [
        _EXPECTED[kind][0] for kind in kinds
    ]
    assert [entry.check_index for entry in report.failed] == [
        index for index, kind in enumerate(kinds) if _EXPECTED[kind][0] == "violated"
    ]
    assert report.mismatched == ()


def test_replay_recomputes_rather_than_returning_the_recorded_outcome() -> None:
    (result,) = _checked(["comparative"])
    (saved,) = result.record.checks
    record = CheckRecord(checks=(saved.model_copy(update={"outcome": Inconclusive()}),))

    report = replay(record, relations=_REGISTRY)

    assert [entry.check_index for entry in report.mismatched] == [0]
    assert report.entries[0].recorded_outcome == Inconclusive()
    assert report.entries[0].recomputed.outcome == result.outcome


def test_every_incompatible_check_is_refused_before_any_check_runs() -> None:
    results = _checked(["consistency", "comparative", "best_baseline_consistency"])
    data = json.loads(merge_records(*(result.record for result in results)).model_dump_json())
    data["checks"][1]["inputs"]["relation"]["version"] = "0"
    for key in ("inputs", "batch"):
        target = data["checks"][2][key]
        target["case_schema" if key == "inputs" else "schema_ref"]["version"] = "2"

    with pytest.raises(ReplayCompatibilityError) as raised:
        replay(CheckRecord.model_validate(data), relations=_REGISTRY)

    assert [(item.check_index, item.reason) for item in raised.value.incompatibilities] == [
        (1, "version_mismatch"),
        (2, "schema_mismatch"),
    ]


def test_a_changed_source_digest_warns_and_the_recomputed_record_carries_the_current_one() -> None:
    (result,) = _checked(["consistency"])
    data = json.loads(result.record.model_dump_json())
    data["checks"][0]["inputs"]["relation"]["source_digest"] = "0" * 64

    with pytest.warns(RelationDriftWarning):
        (entry,) = replay(CheckRecord.model_validate(data), relations=_REGISTRY).entries

    current = relation_source_digest(CONSISTENCY)
    assert entry.drift
    assert entry.recorded_relation.source_digest == "0" * 64
    assert entry.current_digest == current
    assert entry.recomputed.record.checks[0].inputs.relation.source_digest == current
    assert entry.matches


def test_composed_reported_generators_take_turns_and_each_batch_checks_to_its_claim() -> None:
    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), ["consistency", "comparative"])
    first, second = artifact.declarations()
    claims = [
        bind(declaration, artifact, case_model=CellPair, relations=_REGISTRY)
        for declaration in (first, second)
    ]
    composed = one_of(
        ReportedEvidence(first, artifact, relations=_REGISTRY),
        ReportedEvidence(second, artifact, relations=_REGISTRY),
    )

    outcomes = [check(claims[call % 2], composed.generate()).outcome for call in range(4)]

    assert [type(outcome) for outcome in outcomes] == [Holds, Violated, Holds, Violated]


class _OtherCase(BaseModel, frozen=True, extra="forbid"):
    """An inline case model that is not the reported relations' case model."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.other", version="1")

    value: float


def test_a_reported_claim_binds_only_for_cell_pairs() -> None:
    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), ["consistency"])
    (declaration,) = artifact.declarations()

    with pytest.raises(CaseModelMismatch):
        bind(declaration, artifact, case_model=_OtherCase, relations=_REGISTRY)


def test_checking_the_same_batch_again_gives_the_same_result() -> None:
    with TemporaryDirectory() as directory:
        artifact = _load(Path(directory), ["compound_consistency"])
    (declaration,) = artifact.declarations()
    claim = bind(declaration, artifact, case_model=CellPair, relations=_REGISTRY)
    batch = ReportedEvidence(declaration, artifact, relations=_REGISTRY).generate()

    first = check(claim, batch)

    assert check(claim, batch) == first
    assert check(claim, batch.saved().typed(CellPair)) == first
