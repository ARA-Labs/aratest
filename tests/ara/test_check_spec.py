"""`check_spec` reports every declared property that would not bind.

Kinds that no installed relation decides need no relation to check: a pending
kind and an unknown kind route without binding. Invalid domains and missing
evidence of the reported relations are checked with those relations, in
`tests/catalog/reported/test_reported_evidence.py`.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from hypothesis import given
from hypothesis import strategies as st

from aratest.ara import AraArtifact, check_spec
from aratest.claims import PENDING_KINDS

_KINDS = st.sampled_from(sorted(PENDING_KINDS)) | st.text(
    alphabet="xyz_", min_size=1, max_size=6
).map(lambda kind: f"unknown_{kind}")


def _claims_md(claim_ids: list[str]) -> str:
    lines = ["# Claims", ""]
    for claim_id in claim_ids:
        lines += [
            f"## {claim_id}: claim {claim_id}",
            f"- **Statement**: The statement of {claim_id}.",
            "- **Status**: supported",
            "- **Falsification criteria**: The comparison fails.",
            "- **Proof**: [E01]",
            "- **Tags**: comparison",
            "",
        ]
    return "\n".join(lines)


@given(
    declared=st.dictionaries(
        st.integers(min_value=1, max_value=20).map(lambda number: f"C{number:02d}"),
        st.lists(_KINDS, min_size=1, max_size=4),
        max_size=4,
    )
)
def test_every_unroutable_property_is_reported_in_claim_and_property_order(
    declared: dict[str, list[str]],
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "logic").mkdir()
        (root / "aratest").mkdir()
        (root / "logic" / "claims.md").write_text(_claims_md(list(declared)), encoding="utf-8")
        claims = [
            {"claim_id": claim_id, "properties": [{"kind": kind, "metric": "m"} for kind in kinds]}
            for claim_id, kinds in reversed(declared.items())
        ]
        (root / "aratest" / "spec.yaml").write_text(
            yaml.safe_dump({"format_version": 7, "evidence": {}, "claims": claims}),
            encoding="utf-8",
        )
        artifact = AraArtifact.load(root)

    problems = check_spec(artifact)

    assert [
        (problem.claim_id, problem.property_index, problem.kind, problem.reason)
        for problem in problems
    ] == [
        (claim_id, index, kind, "pending" if kind in PENDING_KINDS else "unclassified")
        for claim_id in sorted(declared)
        for index, kind in enumerate(declared[claim_id])
    ]
