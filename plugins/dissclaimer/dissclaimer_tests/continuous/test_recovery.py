"""Crash recovery: whatever event the journal ends at, recovery settles and processes exactly once.

A real ARA declares an `invariant` property under the `seed_resampling`
family. A run's directory holds the files its worker would leave: the
request, a complete report whose cases violate the property, and the
worker's outcome. Recovering the full journal is the reference. The journal
is then cut after each event a crash could follow; recovering every cut must
end with the same checks, findings, records, and one settled charge, and
recovering again must add nothing.
"""

from __future__ import annotations

import shutil
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

import yaml
from dissclaimer.continuous._bindings import build_plan
from dissclaimer.continuous._journal import ContinuousState, append, encode, read
from dissclaimer.continuous._models import (
    AgentIdentity,
    CampaignLimits,
    Event,
    RunEnded,
    RunScheduled,
    RunSettings,
    RunStarted,
    ServiceConfig,
    ServiceStarted,
    SessionSettings,
    WorkerOutcome,
)
from dissclaimer.continuous._service import Session, campaign_identity
from dissclaimer.continuous._state_dir import StateDir, make_private_directory

from aratest.ara import AraArtifact
from aratest.catalog.cases import Run, RunBatch
from aratest.claims import Case, CaseBatch, Coverage, RelationRegistry, schema_ref_of
from aratest.experiments import (
    ExperimentReport,
    FamilyRegistry,
    experiment_request,
    write_report_atomically,
)
from aratest.persistence import atomic_publish_exclusive
from aratest.records import load_record, replay

_T0: Final = datetime(2026, 10, 1, tzinfo=UTC)
_SETTINGS: Final = SessionSettings(limits=CampaignLimits(max_runs=1))
_CLAIMS: Final = """# Claims

## C01: claim C01
- **Statement**: Accuracy stays above one half across seeds.
- **Status**: supported
- **Falsification criteria**: The accuracy falls below one half.
- **Proof**: [E01]
- **Tags**: generative
"""


def _write_ara(root: Path) -> None:
    (root / "logic").mkdir(parents=True)
    (root / "logic" / "claims.md").write_text(_CLAIMS, encoding="utf-8")
    (root / "aratest").mkdir()
    spec = {
        "format_version": 7,
        "evidence": {},
        "claims": [
            {
                "claim_id": "C01",
                "properties": [
                    {
                        "kind": "invariant",
                        "metric": "acc",
                        "statistic": "mean",
                        "band": {"lower": 0.5},
                    }
                ],
                "families": [
                    {
                        "family_id": "seed_resampling",
                        "version": "1",
                        "params": {"metric": "acc", "n_seeds": 2},
                    }
                ],
            }
        ],
    }
    (root / "aratest" / "spec.yaml").write_text(yaml.safe_dump(spec), encoding="utf-8")


def _violating_report() -> ExperimentReport:
    cases = tuple(
        Case[RunBatch](
            case_id=f"seed-{seed}",
            value=RunBatch(
                metric="acc",
                reference=(Run(run_id="ref", value=0.25),),
                treatment=(Run(run_id="t", value=0.25, setting={"seed": seed}),),
            ),
        )
        for seed in (1, 2)
    )
    batch = CaseBatch[RunBatch](
        schema_ref=schema_ref_of(RunBatch),
        cases=cases,
        coverage=Coverage(expected=2, obtained=2, complete=True),
    )
    return ExperimentReport(format_version="1", status="complete", batch=batch.saved())


def _session(state_dir: StateDir, ara: Path, state: ContinuousState) -> Session:
    artifact = AraArtifact.load(ara)
    plan = build_plan(
        artifact, families=FamilyRegistry.default(), relations=RelationRegistry.default()
    )
    agent = AgentIdentity(
        name="third-party",
        entry_point="third_party_agent:create",
        distribution="third-party-agent",
        distribution_version="1",
        config_sha256="0" * 64,
    )
    identity = campaign_identity(
        ara, artifact, plan, agent, RunSettings(run_usd=Decimal(2), run_timeout_seconds=60)
    )
    return Session(
        state_dir=state_dir,
        ara=ara,
        config=ServiceConfig(identity=identity, settings=_SETTINGS, plan=plan.summary),
        plan=plan,
        agent_config={},
        trusted=False,
        state=state,
        settings=_SETTINGS,
        say=lambda message: None,
        confirm_cleanup=frozenset(),
    )


def _recover(state_dir: StateDir, ara: Path) -> ContinuousState:
    """One `start` session's recovery, as `start` runs it, on the journal now on disk."""

    state = ContinuousState()
    for event in read(state_dir.journal, repair=True):
        state.apply(event)
    session = _session(state_dir, ara, state)
    session.emit(ServiceStarted, settings=_SETTINGS, pid=1)
    session.recover()
    return session.state


def _crashed_run(root: Path) -> tuple[StateDir, Path]:
    """A state directory whose journal ends with run r0000000001 started, its files written."""

    ara = root / "ara"
    _write_ara(ara)
    state_dir = StateDir(root / "state")
    make_private_directory(state_dir.root)
    plan = build_plan(
        AraArtifact.load(ara),
        families=FamilyRegistry.default(),
        relations=RelationRegistry.default(),
    )
    (planned,) = plan.runnable
    run_directory = state_dir.run("r0000000001")
    make_private_directory(run_directory)
    request = experiment_request(
        planned.family, planned.binding, ara_path=ara, output_path=run_directory / "report.json"
    )
    atomic_publish_exclusive(
        run_directory / "request.json", request.model_dump_json().encode("utf-8")
    )
    write_report_atomically(_violating_report(), request.output_path)
    outcome = WorkerOutcome(
        run_id="r0000000001", returned_path=request.output_path, cancel_requested=False
    )
    atomic_publish_exclusive(
        run_directory / "outcome.json", outcome.model_dump_json().encode("utf-8")
    )
    events: list[Event] = [
        ServiceStarted(seq=0, at=_T0, settings=_SETTINGS, pid=1),
        RunScheduled(
            seq=1,
            at=_T0,
            run_id="r0000000001",
            binding_key=planned.key,
            attempt=1,
            reserved_usd=Decimal(2),
            admission_day=date(2026, 10, 1),
        ),
        RunStarted(seq=2, at=_T0, run_id="r0000000001", pid=1),
    ]
    for event in events:
        append(state_dir.journal, event)
    return state_dir, ara


def _outcome(state: ContinuousState) -> tuple[object, ...]:
    return (
        {key: check.outcome for key, check in state.checks.items()},
        {key: finding.occurrences for key, finding in state.findings.items()},
        state.charged_total,
        [run.phase for run in state.runs.values()],
    )


def test_recovery_from_every_crash_point_settles_and_processes_the_run_exactly_once() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        state_dir, ara = _crashed_run(root / "reference")
        reference = _recover(state_dir, ara)
        journal = read(state_dir.journal, repair=False)
        records = sorted(
            path
            for path in state_dir.root.rglob("*.json")
            if "records" in path.parts or "cumulative" in path.parts
        )

        assert {scope for scope, _ in reference.findings} == {"run", "cumulative"}
        assert reference.charged_total == Decimal(2)
        assert sum(isinstance(event, RunEnded) for event in journal) == 1
        assert len(records) == 2
        for record in records:
            (entry,) = replay(load_record(record), relations=RelationRegistry.default()).entries
            assert entry.matches

        session_start = next(
            index
            for index, event in enumerate(journal)
            if index and isinstance(event, ServiceStarted)
        )
        for cut in range(session_start + 1, len(journal)):
            crashed = root / f"cut-{cut}"
            shutil.copytree(root / "reference", crashed)
            crashed_state = StateDir(crashed / "state")
            crashed_state.journal.write_bytes(b"".join(encode(event) for event in journal[:cut]))

            recovered = _recover(crashed_state, crashed / "ara")
            again = _recover(crashed_state, crashed / "ara")

            assert _outcome(recovered) == _outcome(reference), f"cut after event {cut - 1}"
            assert _outcome(again) == _outcome(reference)
            events = read(crashed_state.journal, repair=False)
            assert sum(isinstance(event, RunEnded) for event in events) == 1


def test_a_run_scheduled_but_never_started_is_abandoned_without_a_charge() -> None:
    with TemporaryDirectory() as directory:
        state_dir, ara = _crashed_run(Path(directory))
        journal = read(state_dir.journal, repair=False)
        state_dir.journal.write_bytes(b"".join(encode(event) for event in journal[:2]))

        recovered = _recover(state_dir, ara)

        assert [run.phase for run in recovered.runs.values()] == ["abandoned"]
        assert (recovered.charged_total, recovered.outstanding_usd, recovered.admitted) == (0, 0, 0)
        assert recovered.checks == {}
