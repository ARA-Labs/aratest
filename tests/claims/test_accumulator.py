"""`Accumulator`: batches added one at a time give `check`'s result on their concatenation.

Claims are bound from a real `spec.yaml` v7 ARA to the catalog's `invariant`
and `monotonic` relations. Hypothesis draws complete batches of equal-valued
and distinct runs, splits them at arbitrary points, and compares the
accumulated result with `check` on the whole batch, then replays the saved
record. Refused additions leave the accumulator as it was.
"""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Final

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from aratest.ara import AraArtifact
from aratest.catalog.cases import Run, RunBatch, RunPair, UnitPair
from aratest.catalog.generative import INVARIANT, MONOTONIC
from aratest.claims import (
    Accumulator,
    BoundClaim,
    Case,
    CaseBatch,
    CaseSchemaMismatch,
    Coverage,
    DuplicateCase,
    NoVerdict,
    RelationRegistry,
    bind,
    check,
    schema_ref_of,
)
from aratest.records import load_record, replay, save_record

_RELATIONS: Final = RelationRegistry((INVARIANT, MONOTONIC))

_PROPERTIES: Final[dict[str, dict[str, Any]]] = {
    "C01": {"kind": "invariant", "metric": "acc", "statistic": "mean", "band": {"lower": 0.5}},
    "C02": {
        "kind": "monotonic",
        "metric": "acc",
        "axis": "budget",
        "direction": "non_decreasing",
        "tolerance": 0.125,
        "include_reference": False,
    },
}


def _claims_md() -> str:
    lines = ["# Claims", ""]
    for claim_id in sorted(_PROPERTIES):
        lines += [
            f"## {claim_id}: claim {claim_id}",
            f"- **Statement**: The statement of {claim_id}.",
            "- **Status**: supported",
            "- **Falsification criteria**: The experiment disagrees.",
            "- **Proof**: [E01]",
            "- **Tags**: generative",
            "",
        ]
    return "\n".join(lines)


def _bound_claims() -> dict[str, BoundClaim[RunBatch]]:
    """Each declared property bound against a real ARA, which is deleted afterwards."""

    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "logic").mkdir()
        (root / "logic" / "claims.md").write_text(_claims_md(), encoding="utf-8")
        (root / "aratest").mkdir()
        spec = {
            "format_version": 7,
            "evidence": {},
            "claims": [
                {"claim_id": claim_id, "properties": [prop]}
                for claim_id, prop in sorted(_PROPERTIES.items())
            ],
        }
        (root / "aratest" / "spec.yaml").write_text(yaml.safe_dump(spec), encoding="utf-8")
        artifact = AraArtifact.load(root)
        return {
            declaration.claim_id: bind(
                declaration, artifact, case_model=RunBatch, relations=_RELATIONS
            )
            for declaration in artifact.declarations()
        }


_CLAIMS: Final = _bound_claims()

_VALUES: Final = st.sampled_from([0.0, 0.25, 0.5, 0.625, 0.75, 1.0])
_RUN_BATCHES: Final = st.builds(
    lambda reference, treatment: RunBatch(
        metric="acc",
        reference=(Run(run_id="ref", value=reference),),
        treatment=tuple(
            Run(run_id=f"t{index}", value=value, setting={"budget": index})
            for index, value in enumerate(treatment, 1)
        ),
    ),
    _VALUES,
    st.lists(_VALUES, min_size=1, max_size=3),
)


def _batch(values: list[RunBatch], *, start: int = 0, missing: int = 0) -> CaseBatch[RunBatch]:
    """Cases `case-<start>`, `case-<start + 1>`, ...; `missing` cases short of complete."""

    cases = tuple(
        Case[RunBatch](case_id=f"case-{index}", value=value)
        for index, value in enumerate(values, start)
    )
    coverage = Coverage(
        expected=len(cases) + missing,
        obtained=len(cases),
        complete=missing == 0,
        reasons=("a run timed out",) if missing else (),
    )
    return CaseBatch[RunBatch](schema_ref=schema_ref_of(RunBatch), cases=cases, coverage=coverage)


def _parts(values: list[RunBatch], cuts: list[int]) -> list[CaseBatch[RunBatch]]:
    """`values` split at `cuts`, keeping each case's index, as complete batches."""

    bounds = [0, *sorted({cut % (len(values) + 1) for cut in cuts}), len(values)]
    return [_batch(values[low:high], start=low) for low, high in pairwise(bounds)]


@given(
    claim_id=st.sampled_from(sorted(_PROPERTIES)),
    values=st.lists(_RUN_BATCHES, min_size=1, max_size=6),
    cuts=st.lists(st.integers(min_value=0, max_value=6), max_size=4),
)
def test_complete_parts_accumulate_to_check_on_their_concatenation(
    claim_id: str, values: list[RunBatch], cuts: list[int]
) -> None:
    claim = _CLAIMS[claim_id]
    accumulator = Accumulator.start(claim)
    for part in _parts(values, cuts):
        accumulator = accumulator.add(part)

    accumulated = accumulator.result()
    whole = check(claim, _batch(values))

    assert accumulated == whole
    assert len(accumulated.record.checks[0].batch.cases) == len(values)
    with TemporaryDirectory() as directory:
        path = Path(directory) / "record.json"
        save_record(accumulated.record, path)
        (entry,) = replay(load_record(path), relations=_RELATIONS).entries
    assert entry.matches
    assert entry.recomputed.outcome == whole.outcome


@pytest.mark.parametrize("claim_id", sorted(_PROPERTIES))
def test_an_empty_accumulator_gives_the_no_cases_result_of_check(claim_id: str) -> None:
    claim = _CLAIMS[claim_id]

    result = Accumulator.start(claim).result()

    assert result == check(claim, _batch([]))
    assert result.outcome == NoVerdict(reason="no_cases")


@given(
    first=st.lists(_RUN_BATCHES, min_size=1, max_size=3),
    second=st.lists(_RUN_BATCHES, min_size=1, max_size=3),
    incomplete_first=st.booleans(),
)
def test_an_incomplete_part_withholds_the_verdict_as_check_does(
    first: list[RunBatch], second: list[RunBatch], incomplete_first: bool
) -> None:
    claim = _CLAIMS["C01"]
    parts = [
        _batch(first, missing=1 if incomplete_first else 0),
        _batch(second, start=len(first), missing=0 if incomplete_first else 1),
    ]
    accumulator = Accumulator.start(claim)
    for part in parts:
        accumulator = accumulator.add(part)
    whole = CaseBatch[RunBatch](
        schema_ref=schema_ref_of(RunBatch),
        cases=(*parts[0].cases, *parts[1].cases),
        coverage=Coverage(
            expected=len(first) + len(second) + 1,
            obtained=len(first) + len(second),
            complete=False,
            reasons=("a run timed out",),
        ),
    )

    result = accumulator.result()

    assert result == check(claim, whole)
    assert result.outcome == NoVerdict(reason="incomplete_coverage", detail="a run timed out")


def _run_pair_batch() -> Any:
    pair = RunPair(
        metric="acc",
        factor="optimizer",
        baseline_value="sgd",
        substituted_value="adam",
        pairs=(
            UnitPair(
                unit="u",
                baseline=Run(run_id="b", value=0.5, unit="u", setting={"optimizer": "sgd"}),
                substituted=Run(run_id="s", value=0.5, unit="u", setting={"optimizer": "adam"}),
            ),
        ),
    )
    return CaseBatch[RunPair](
        schema_ref=schema_ref_of(RunPair),
        cases=(Case[RunPair](case_id="other", value=pair),),
        coverage=Coverage(expected=1, obtained=1, complete=True),
    )


@given(values=st.lists(_RUN_BATCHES, min_size=1, max_size=4))
def test_a_refused_addition_leaves_the_accumulator_unchanged(values: list[RunBatch]) -> None:
    claim = _CLAIMS["C02"]
    accumulator = Accumulator.start(claim).add(_batch(values))
    before = accumulator.result()

    with pytest.raises(DuplicateCase):
        accumulator.add(_batch(values[:1]))
    with pytest.raises(CaseSchemaMismatch):
        accumulator.add(_run_pair_batch())

    assert accumulator.result() == before
    assert accumulator.coverage == Coverage(
        expected=len(values), obtained=len(values), complete=True
    )
