"""Property and finding keys, record paths, and the journal events a property check owes.

A property key names one declared property: its claim, relation kind and
version, and validated domain. A finding key names that property under one
family binding (its family and validated parameters). Both are SHA-256
digests of canonical JSON, so record paths are made only of fixed names, run
IDs, and hex digests: no claim, family, or kind text ever becomes a path
component. A cumulative finding is kept apart from a per-run one by its
scope, so the two never merge.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from pydantic import JsonValue

from aratest.claims import Holds, Inconclusive, NoVerdict, NoVerdictReason, Outcome, Violated
from dissclaimer.continuous._journal import ContinuousState
from dissclaimer.continuous._models import (
    BindingKey,
    CheckOutcomeTag,
    CheckScope,
    Event,
    FindingOpened,
    FindingRecurred,
    PropertyChecked,
    finding_id_of,
    json_digest,
)


def property_key(
    claim_id: str, kind: str, relation_version: str, domain: Mapping[str, JsonValue]
) -> str:
    """The digest naming one declared property, independent of any family binding."""

    return json_digest(
        {
            "claim_id": claim_id,
            "kind": kind,
            "relation_version": relation_version,
            "domain": dict(domain),
        }
    )


def finding_key(
    claim_id: str,
    kind: str,
    relation_version: str,
    domain: Mapping[str, JsonValue],
    binding: BindingKey,
    params: Mapping[str, JsonValue],
) -> str:
    """The digest naming one declared property under one family binding.

    Witness case IDs and refinements are not part of it: they differ from
    run to run and are recorded per occurrence.
    """

    return json_digest(
        {
            "claim_id": claim_id,
            "kind": kind,
            "relation_version": relation_version,
            "domain": dict(domain),
            "family_id": binding.family_id,
            "family_version": binding.family_version,
            "params": dict(params),
        }
    )


def run_record_path(run_id: str, key: str) -> Path:
    """Where the record of property `key` violated on run `run_id` goes, under the state."""

    return Path("runs") / run_id / "records" / f"{key}.json"


def cumulative_record_path(key: str, run_id: str) -> Path:
    """Where the cumulative record of finding `key` after run `run_id` goes, under the state."""

    return Path("cumulative") / key / f"{run_id}.json"


def outcome_tag(outcome: Outcome) -> CheckOutcomeTag:
    """The journal tag of a check's outcome."""

    match outcome:
        case Holds():
            return "holds"
        case Violated():
            return "violated"
        case Inconclusive():
            return "inconclusive"
        case NoVerdict():
            return "no_verdict"


def owed_events(
    state: ContinuousState,
    *,
    run_id: str,
    scope: CheckScope,
    key: str,
    outcome: CheckOutcomeTag,
    reason: NoVerdictReason | None,
    record_path: Path | None,
    seq: int,
    at: datetime,
) -> tuple[Event, ...]:
    """The events still missing for one property check of `run_id`, numbered from `seq`.

    A check not yet journaled owes its `PropertyChecked`; a violated check
    whose finding does not list the run yet owes `FindingOpened` (the key's
    first violation in `scope`) or `FindingRecurred`. A check already fully
    journaled owes nothing, so processing a run again is idempotent. When the
    check is already journaled, its recorded outcome and path are used.
    """

    events: list[Event] = []
    journaled = state.check_of(run_id, scope, key)
    if journaled is None:
        events.append(
            PropertyChecked(
                seq=seq,
                at=at,
                run_id=run_id,
                scope=scope,
                finding_key=key,
                outcome=outcome,
                reason=reason,
                record_path=record_path if outcome == "violated" else None,
            )
        )
        violated_path = record_path if outcome == "violated" else None
    else:
        violated_path = journaled.record_path if journaled.outcome == "violated" else None
    if violated_path is None or state.occurred_in(scope, key, run_id):
        return tuple(events)
    next_seq = seq + len(events)
    finding = state.findings.get((scope, key))
    if finding is None:
        events.append(
            FindingOpened(
                seq=next_seq,
                at=at,
                finding_id=finding_id_of(next_seq),
                finding_key=key,
                scope=scope,
                run_id=run_id,
                record_path=violated_path,
            )
        )
    else:
        events.append(
            FindingRecurred(
                seq=next_seq,
                at=at,
                finding_id=finding.finding_id,
                run_id=run_id,
                record_path=violated_path,
            )
        )
    return tuple(events)
