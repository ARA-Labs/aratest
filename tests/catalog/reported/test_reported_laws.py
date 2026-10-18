"""The reported relations are commutative monoids over their observations.

Each relation is bound against a real ARA written to a temporary directory.
Cases sit at the positions the binding resolved, with drawn numbers, so
`check_relation_laws` exercises every outcome the gate can give.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Protocol

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from aratest.ara import AraArtifact
from aratest.catalog.reported import (
    BEST_BASELINE_CONSISTENCY,
    COMPARATIVE,
    COMPOUND_CONSISTENCY,
    CONSISTENCY,
    CellPair,
    ReportedPairing,
)
from aratest.claims import (
    Binding,
    Case,
    Decided,
    Holds,
    Measurement,
    MeasurementSet,
    MonoidalRelation,
    check_relation_laws,
)

_CLAIMS = """# Claims

## C01: Ours is best
- **Statement**: Ours beats every method across all datasets and backbones.
- **Status**: supported
- **Falsification criteria**: Another method wins somewhere.
- **Proof**: [E01]
- **Tags**: comparison
"""

_METHODS = ("Ours", "Base", "Other")
_DATASETS = ("A", "B", "C", "ID")


def _table(backbone: str) -> str:
    lines = ["# Results", "", f"| Method | {' | '.join(_DATASETS)} |", "|---" * 5 + "|"]
    for index, method in enumerate(_METHODS):
        values = " | ".join(f"{70 + 5 * index + len(backbone)}.{column}" for column in range(4))
        lines.append(f"| {method} | {values} |")
    return "\n".join(lines) + "\n"


def _artifact(root: Path, properties: list[dict[str, JsonValue]]) -> AraArtifact:
    evidence = {
        f"evidence/tables/{backbone}.md": {
            "metric": {"name": "acc"},
            "axes": {"Method": "method", "column": "dataset"},
            "at": {"backbone": backbone},
        }
        for backbone in ("R18", "R50")
    }
    files = {
        "logic/claims.md": _CLAIMS,
        "aratest/spec.yaml": yaml.safe_dump(
            {
                "format_version": 7,
                "evidence": evidence,
                "claims": [{"claim_id": "C01", "properties": properties}],
            }
        ),
        **{path: _table(path.split("/")[-1].removesuffix(".md")) for path in evidence},
    }
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return AraArtifact.load(root)


class _Reported(MonoidalRelation[Any, CellPair, Any], ReportedPairing[Any], Protocol):
    """A reported relation: a relation in monoid form that resolves its own cases."""


_SCOPE: dict[str, JsonValue] = {
    "over": "dataset",
    "in_scope": ["A", "B"],
    "where": {"backbone": "R18"},
}
_CASES: list[tuple[_Reported, dict[str, JsonValue]]] = [
    (
        CONSISTENCY,
        {"treatment": {"method": "Ours"}, "baseline": {"method": "Base"}, "min_pass": 1, **_SCOPE},
    ),
    (
        COMPARATIVE,
        {"subject": {"method": "Ours"}, "reference": {"method": "Base"}, "widen": ["C"], **_SCOPE},
    ),
    (
        COMPOUND_CONSISTENCY,
        {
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
    ),
    (
        BEST_BASELINE_CONSISTENCY,
        {
            "treatment": {"method": "Ours"},
            "baseline_axis": "method",
            "group": "backbone",
            "groups": ["R18", "R50"],
            "group_overrides": {"R50": {"in_scope": ["A"]}},
            "over": "dataset",
            "in_scope": ["A", "B"],
        },
    ),
]


def _bound(relation: _Reported, domain: dict[str, JsonValue]) -> Binding[Any, CellPair]:
    data = {"metric": "acc", "comparator": "gt", **domain}
    with TemporaryDirectory() as directory:
        artifact = _artifact(Path(directory), [{"kind": relation.kind, **data}])
    return relation.bind("C01", relation.domain_model.model_validate(data), artifact)


def _revalued(measurement: Measurement) -> st.SearchStrategy[Measurement]:
    return st.builds(
        lambda value, precision, approximate: measurement.model_copy(
            update={"value": value, "precision": precision, "approximate": approximate}
        ),
        st.sampled_from([60.0, 70.0, 70.2, 70.6, 80.0]),
        st.sampled_from([1.0, 0.1]),
        st.booleans(),
    )


def _revalued_pair(pair: CellPair) -> st.SearchStrategy[CellPair]:
    return st.builds(CellPair, subject=_revalued(pair.subject), reference=_revalued(pair.reference))


def _positioned(
    relation: _Reported, binding: Binding[Any, CellPair]
) -> st.SearchStrategy[Case[CellPair]]:
    """Cases at the positions the binding resolved, under their own IDs, with drawn numbers."""

    resolution = relation.resolve(binding.domain, MeasurementSet(measurements=binding.measurements))
    return st.sampled_from(resolution.cases).flatmap(
        lambda case: _revalued_pair(case.value).map(
            lambda pair: Case[CellPair](case_id=case.case_id, value=pair)
        )
    )


@pytest.mark.parametrize(("relation", "domain"), _CASES, ids=lambda item: getattr(item, "kind", ""))
def test_reported_relations_satisfy_the_monoid_laws(
    relation: _Reported, domain: dict[str, JsonValue]
) -> None:
    binding = _bound(relation, domain)
    check_relation_laws(
        relation, _positioned(relation, binding).map(lambda case: case.value), binding=binding
    )


def _fold(
    relation: _Reported, binding: Binding[Any, CellPair], cases: list[Case[CellPair]]
) -> Decided:
    return relation.fold(binding.domain, [relation.observe(binding, case) for case in cases])


@pytest.mark.parametrize(("relation", "domain"), _CASES, ids=lambda item: getattr(item, "kind", ""))
def test_observing_the_same_reported_positions_again_changes_nothing(
    relation: _Reported, domain: dict[str, JsonValue]
) -> None:
    binding = _bound(relation, domain)

    @given(
        st.lists(_positioned(relation, binding), min_size=1, unique_by=lambda case: case.case_id)
    )
    def repeated(chosen: list[Case[CellPair]]) -> None:
        once = _fold(relation, binding, chosen)
        assert _fold(relation, binding, [*chosen, *reversed(chosen)]) == once

    repeated()


def test_distinct_positions_with_equal_numbers_count_separately() -> None:
    domain: dict[str, JsonValue] = {**_CASES[0][1], "min_pass": 2}
    binding = _bound(CONSISTENCY, domain)
    cases = CONSISTENCY.resolve(binding.domain, MeasurementSet(measurements=binding.measurements))
    equal = [
        case.model_copy(
            update={
                "value": CellPair(
                    subject=case.value.subject.model_copy(update={"value": 80.0}),
                    reference=case.value.reference.model_copy(update={"value": 70.0}),
                )
            }
        )
        for case in cases.cases
    ]

    assert len(equal) == 2
    assert _fold(CONSISTENCY, binding, equal).outcome == Holds()
