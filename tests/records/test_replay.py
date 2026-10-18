"""Replay refuses every check it cannot rerun, and an entry compares like for like.

A record is data: replay routes each recorded kind only through the
relations the caller supplies, and refuses the whole record, listing every
incompatible check, before anything runs. These cases need no relation.

Rerunning observe, fold, and refine on saved batches (equal outcomes and
witnesses after check, save, load, and replay; several properties; a
deliberately different recorded outcome; version and schema mismatches; and
digest drift) is exercised with the reported catalog relations in
`tests/catalog/reported/test_reported_replay.py`. No stand-in relation is
used here.
"""

from __future__ import annotations

from typing import ClassVar

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from aratest.claims import (
    PENDING_KINDS,
    BoundInputs,
    CaseBatch,
    CheckRecord,
    Coverage,
    Declaration,
    Holds,
    Inconclusive,
    NoVerdict,
    Outcome,
    PropertyCheck,
    Refinement,
    RelationIdentity,
    RelationRegistry,
    SavedBinding,
    SchemaRef,
    StatusPolicy,
)
from aratest.claims._evaluate import claim_result
from aratest.records import (
    ReplayCompatibilityError,
    ReplayEntry,
    replay,
)


class _Run(BaseModel, frozen=True, extra="forbid"):
    """An inline case model."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.run", version="1")

    value: float


_EMPTY = CaseBatch[_Run](
    schema_ref=_Run.case_schema,
    cases=(),
    coverage=Coverage(expected=0, obtained=0, complete=True),
).saved()
_TEXT = st.text(min_size=1, max_size=8).filter(str.strip)
_UNKNOWN_KINDS = _TEXT.filter(lambda kind: kind not in PENDING_KINDS)


def _inputs(claim_id: str, kind: str, digest: str | None = None) -> BoundInputs:
    return BoundInputs(
        declaration=Declaration(claim_id=claim_id, kind=kind, domain={"threshold": 0.85}),
        relation=RelationIdentity(kind=kind, version="1", source_digest=digest),
        binding=SavedBinding(claim_id=claim_id, revision="r1", domain={"threshold": 0.85}),
        case_schema=_Run.case_schema,
    )


def _check(claim_id: str, kind: str) -> PropertyCheck:
    return PropertyCheck(
        inputs=_inputs(claim_id, kind),
        batch=_EMPTY,
        policy=StatusPolicy.DEFAULT,
        outcome=NoVerdict(reason="no_cases"),
    )


@given(kinds=st.lists(_UNKNOWN_KINDS | st.sampled_from(sorted(PENDING_KINDS)), min_size=1))
def test_every_check_of_an_unreplayable_record_is_reported(kinds: list[str]) -> None:
    record = CheckRecord(
        checks=tuple(_check(f"C{index}", kind) for index, kind in enumerate(kinds))
    )

    with pytest.raises(ReplayCompatibilityError) as raised:
        replay(record, relations=RelationRegistry.default())

    reported = raised.value.incompatibilities
    assert [item.check_index for item in reported] == list(range(len(kinds)))
    assert [item.claim_id for item in reported] == [f"C{index}" for index in range(len(kinds))]
    for item, kind in zip(reported, kinds, strict=True):
        expected = "pending_kind" if kind in PENDING_KINDS else "missing_kind"
        assert (item.kind, item.reason, item.installed_version) == (kind, expected, None)


_OUTCOMES: list[Outcome] = [Holds(), Inconclusive(), NoVerdict(reason="no_cases")]


def _entry(
    recorded_digest: str | None,
    current_digest: str,
    recorded: tuple[Outcome, Refinement | None, float | None],
    recomputed: tuple[Outcome, Refinement | None, float | None],
) -> ReplayEntry:
    outcome, refinement, statistic = recomputed
    result = claim_result(
        _inputs("C1", "threshold", current_digest),
        _EMPTY,
        StatusPolicy.DEFAULT,
        outcome,
        refinement=refinement,
        statistic=statistic,
    )
    return ReplayEntry(
        check_index=0,
        claim_id="C1",
        recorded_relation=RelationIdentity(
            kind="threshold", version="1", source_digest=recorded_digest
        ),
        current_digest=current_digest,
        recorded_outcome=recorded[0],
        recorded_refinement=recorded[1],
        recorded_statistic=recorded[2],
        recomputed=result,
    )


@pytest.mark.parametrize(
    ("recorded_digest", "drift"),
    [("abc", False), ("old", True), (None, True)],
    ids=["same-digest", "other-digest", "no-recorded-digest"],
)
def test_an_entry_drifts_when_the_recorded_digest_is_not_the_current_one(
    recorded_digest: str | None, drift: bool
) -> None:
    result = (Holds(), None, 0.5)

    assert _entry(recorded_digest, "abc", result, result).drift is drift


@given(
    recorded=st.tuples(
        st.sampled_from(_OUTCOMES),
        st.none() | st.builds(Refinement, label=st.sampled_from(["a", "b"])),
        st.none() | st.sampled_from([0.0, 0.5]),
    ),
    recomputed=st.tuples(
        st.sampled_from(_OUTCOMES),
        st.none() | st.builds(Refinement, label=st.sampled_from(["a", "b"])),
        st.none() | st.sampled_from([0.0, 0.5]),
    ),
)
def test_an_entry_matches_only_on_equal_outcome_refinement_and_statistic(
    recorded: tuple[Outcome, Refinement | None, float | None],
    recomputed: tuple[Outcome, Refinement | None, float | None],
) -> None:
    entry = _entry("abc", "abc", recorded, recomputed)

    assert entry.matches is (recorded == recomputed)
    assert entry.recomputed.outcome == recomputed[0]
