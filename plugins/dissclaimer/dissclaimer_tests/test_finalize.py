"""What the OpenHands agent publishes, given the model's draft and how the run stopped.

Drafts are inline JSON bytes checked against the real `report_schema` of an
inline case model; every outcome is the production `finalize` result.
"""

from __future__ import annotations

import json
from typing import ClassVar, Final, get_args

import pytest
from dissclaimer.agents.openhands import (
    AccountingState,
    ExtractedFile,
    SessionStop,
    StopKind,
    SupportRejected,
    SupportVerified,
    finalize,
    report_validator,
)
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from aratest.claims import SchemaRef
from aratest.experiments import ExperimentReport, report_schema


class Score(BaseModel, frozen=True, extra="forbid"):
    case_schema: ClassVar[SchemaRef] = SchemaRef(id="dissclaimer-tests.score", version="1")

    value: float


_VALIDATOR: Final = report_validator(report_schema(Score))
_SUPPORT_DIR: Final = "report.json.support"
_NO_SUPPORT: Final = SupportVerified(directory_name=_SUPPORT_DIR, files=())
_CLEAN: Final = SessionStop(kind="finished", accounting="measured", detail="finished")
_STOPPED_KINDS: Final = tuple(kind for kind in get_args(StopKind) if kind != "finished")
_BUDGET_KINDS: Final = ("cost_exhausted", "iterations_exhausted", "wall_timeout")


def _batch(values: list[float], *, expected: int | None = None) -> dict[str, object]:
    total = len(values) if expected is None else expected
    complete = total == len(values)
    return {
        "schema_ref": {"id": "dissclaimer-tests.score", "version": "1"},
        "cases": [
            {"case_id": f"case-{index}", "value": {"value": value}}
            for index, value in enumerate(values)
        ],
        "coverage": {
            "expected": total,
            "obtained": len(values),
            "complete": complete,
            "reasons": [] if complete else ["gave_up"],
        },
    }


def _draft(status: str, values: list[float] | None = None, **extra: object) -> bytes:
    document: dict[str, object] = {"format_version": "1", "status": status}
    if values is not None:
        short = status in ("incomplete", "failed")
        document["batch"] = _batch(values, expected=len(values) + short)
    if status in ("incomplete", "failed"):
        document["reason"] = {"code": "gave_up", "detail": "the model stopped"}
    if status == "declined":
        document["reason"] = {"code": "not_admitted", "detail": "unsuitable task"}
    document.update(extra)
    return json.dumps(document).encode("utf-8")


def _stop(kind: StopKind, accounting: str = "measured") -> SessionStop:
    return SessionStop.model_validate({"kind": kind, "accounting": accounting, "detail": kind})


def _cases(report: ExperimentReport) -> list[tuple[str, object]]:
    if report.batch is None:
        return []
    return [(case.case_id, case.value) for case in report.batch.cases]


_DRAFTS: Final = (
    _draft("complete", [1.0, 2.0]),
    _draft("complete", []),
    _draft("incomplete", [0.5]),
    _draft("failed", [3.0]),
    _draft("failed"),
    _draft("declined"),
)


@pytest.mark.parametrize("draft", _DRAFTS)
@pytest.mark.parametrize("accounting", ["measured", "subscription"])
def test_a_clean_finish_keeps_the_drafts_status_cases_and_reason(
    draft: bytes, accounting: AccountingState
) -> None:
    expected = ExperimentReport.model_validate_json(draft)

    report = finalize(
        draft,
        SessionStop(kind="finished", accounting=accounting, detail="finished"),
        _VALIDATOR,
        _NO_SUPPORT,
    )

    assert (report.status, report.reason, report.batch) == (
        expected.status,
        expected.reason,
        expected.batch,
    )


@pytest.mark.parametrize(
    "draft",
    [
        None,
        b"",
        b"not json",
        b"\xff\xfe",
        b'{"format_version": "1", "status": "complete", "status": "declined"}',
        _draft("complete", [1.0]).replace(b"1.0", b"NaN"),
        _draft("complete", [1.0]).replace(b'"value": 1.0', b'"value": "high"'),
        _draft("complete", [1.0]).replace(b"dissclaimer-tests.score", b"another.schema"),
        _draft("complete", [1.0], verdict="holds"),
        _draft("incomplete", []),
        json.dumps({"status": "complete"}).encode(),
    ],
    ids=[
        "missing",
        "empty",
        "not-json",
        "not-utf8",
        "duplicate-key",
        "nan",
        "wrong-case-type",
        "wrong-case-schema",
        "extra-field",
        "incomplete-without-cases",
        "no-format-version",
    ],
)
def test_an_unusable_draft_after_a_clean_finish_fails_as_gave_up(draft: bytes | None) -> None:
    report = finalize(draft, _CLEAN, _VALIDATOR, _NO_SUPPORT)

    assert report.status == "failed"
    assert report.reason is not None and report.reason.code == "gave_up"
    assert report.batch is None


@pytest.mark.parametrize("kind", _BUDGET_KINDS)
@pytest.mark.parametrize("status", ["complete", "incomplete"])
def test_a_budget_stop_keeps_partial_cases_as_incomplete_budget_exhausted(
    kind: StopKind, status: str
) -> None:
    draft = _draft(status, [1.0, 2.5])
    original = ExperimentReport.model_validate_json(draft)

    report = finalize(draft, _stop(kind), _VALIDATOR, _NO_SUPPORT)

    assert report.status == "incomplete"
    assert report.reason is not None and report.reason.code == "budget_exhausted"
    assert report.batch is not None and original.batch is not None
    assert report.batch.coverage.complete is False
    assert "budget_exhausted" in report.batch.coverage.reasons
    assert _cases(report) == _cases(original)
    assert (report.batch.coverage.expected, report.batch.coverage.obtained) == (
        original.batch.coverage.expected,
        original.batch.coverage.obtained,
    )


@pytest.mark.parametrize("kind", ["cancelled", "conversation_failed", "provider_rejected"])
def test_a_cancelled_or_failed_conversation_keeps_partial_cases_as_gave_up(
    kind: StopKind,
) -> None:
    report = finalize(_draft("complete", [4.0]), _stop(kind), _VALIDATOR, _NO_SUPPORT)

    assert report.status == "incomplete"
    assert report.reason is not None and report.reason.code == "gave_up"
    assert _cases(report) == [("case-0", {"value": 4.0})]


@pytest.mark.parametrize("kind", _STOPPED_KINDS)
@pytest.mark.parametrize(
    "draft",
    [None, _draft("complete", []), _draft("declined"), _draft("failed")],
    ids=["missing", "empty-batch", "declined", "failed-without-batch"],
)
def test_a_stop_without_cases_fails_and_never_claims_a_batch(
    kind: StopKind, draft: bytes | None
) -> None:
    report = finalize(draft, _stop(kind), _VALIDATOR, _NO_SUPPORT)

    assert report.status == "failed"
    assert report.batch is None


def test_a_workspace_that_never_started_is_environment_unbuildable() -> None:
    report = finalize(
        _draft("complete", [1.0]), _stop("workspace_start_failed"), _VALIDATOR, _NO_SUPPORT
    )

    assert report.status == "failed"
    assert report.reason is not None and report.reason.code == "environment_unbuildable"


@given(
    kind=st.sampled_from(get_args(StopKind)),
    draft=st.sampled_from(_DRAFTS),
)
def test_unresolved_accounting_never_yields_a_usable_report(kind: StopKind, draft: bytes) -> None:
    report = finalize(draft, _stop(kind, "unresolved"), _VALIDATOR, _NO_SUPPORT)

    assert report.status == "failed"
    assert report.batch is None or report.batch.coverage.complete is False


@given(
    kind=st.sampled_from(_STOPPED_KINDS),
    draft=st.sampled_from(_DRAFTS),
    accounting=st.sampled_from(["measured", "subscription", "unresolved"]),
)
def test_a_stopped_run_never_publishes_complete_coverage_or_new_cases(
    kind: StopKind, draft: bytes, accounting: str
) -> None:
    original = ExperimentReport.model_validate_json(draft)

    report = finalize(draft, _stop(kind, accounting), _VALIDATOR, _NO_SUPPORT)

    assert report.status != "complete"
    assert report.batch is None or report.batch.coverage.complete is False
    assert _cases(report) in ([], _cases(original))
    if original.status in ("failed", "declined"):
        assert report.status == "failed"


def test_support_references_carry_the_hosts_digest_not_the_drafts() -> None:
    host_digest = "a" * 64
    support = SupportVerified(
        directory_name=_SUPPORT_DIR,
        files=(ExtractedFile(path="runner.py", size=12, sha256=host_digest),),
    )
    draft = _draft(
        "complete",
        [1.0],
        supporting_files=[{"path": "runner.py", "description": "runner", "sha256": "b" * 64}],
    )

    report = finalize(draft, _CLEAN, _VALIDATOR, support)

    assert report.status == "complete"
    [ref] = report.supporting_files
    assert (ref.path, ref.description, ref.sha256) == (
        f"{_SUPPORT_DIR}/runner.py",
        "runner",
        host_digest,
    )


@pytest.mark.parametrize(
    ("extracted", "cited", "resolved"),
    [
        (("runner.py",), "support/runner.py", "runner.py"),
        (("diffs/full.diff",), "support/diffs/full.diff", "diffs/full.diff"),
        (("runner.py", "support/runner.py"), "support/runner.py", "support/runner.py"),
        (("runner.py",), "logs/runner.py", None),
        (("runner.py",), "support/support/runner.py", None),
    ],
    ids=["prefixed", "prefixed-nested", "exact-match-wins", "other-prefix", "double-prefix"],
)
def test_a_draft_path_written_from_inside_the_support_directory_resolves_once(
    extracted: tuple[str, ...], cited: str, resolved: str | None
) -> None:
    support = SupportVerified(
        directory_name=_SUPPORT_DIR,
        files=tuple(
            ExtractedFile(path=path, size=1, sha256=f"{index:064x}")
            for index, path in enumerate(extracted)
        ),
    )
    draft = _draft("complete", [1.0], supporting_files=[{"path": cited}])

    report = finalize(draft, _CLEAN, _VALIDATOR, support)

    if resolved is None:
        assert report.status == "failed"
        assert report.supporting_files == ()
    else:
        assert report.status == "complete"
        [ref] = report.supporting_files
        assert (ref.path, ref.sha256) == (
            f"{_SUPPORT_DIR}/{resolved}",
            f"{extracted.index(resolved):064x}",
        )


@pytest.mark.parametrize(
    "support",
    [
        SupportVerified(directory_name=_SUPPORT_DIR, files=()),
        SupportRejected(detail="a member is a symlink"),
    ],
    ids=["reference-to-a-missing-file", "rejected-archive"],
)
def test_a_complete_draft_with_unverifiable_support_fails(
    support: SupportVerified | SupportRejected,
) -> None:
    draft = _draft("complete", [1.0], supporting_files=[{"path": "runner.py"}])

    report = finalize(draft, _CLEAN, _VALIDATOR, support)

    assert report.status == "failed"
    assert report.reason is not None and report.reason.code == "gave_up"
    assert report.supporting_files == ()


def test_an_unusable_draft_still_references_every_extracted_file_for_inspection() -> None:
    files = (
        ExtractedFile(path="runner.py", size=1, sha256="c" * 64),
        ExtractedFile(path="logs/run.txt", size=1, sha256="d" * 64),
    )

    report = finalize(
        None, _CLEAN, _VALIDATOR, SupportVerified(directory_name=_SUPPORT_DIR, files=files)
    )

    assert report.status == "failed"
    assert [(ref.path, ref.sha256) for ref in report.supporting_files] == [
        (f"{_SUPPORT_DIR}/runner.py", "c" * 64),
        (f"{_SUPPORT_DIR}/logs/run.txt", "d" * 64),
    ]


@pytest.mark.parametrize("kind", get_args(StopKind))
def test_a_report_never_repeats_the_credential(kind: StopKind) -> None:
    secret = "sk-isolated-test-credential"
    draft = _draft("declined").replace(b"unsuitable task", secret.encode())

    report = finalize(draft, _stop(kind), _VALIDATOR, _NO_SUPPORT, forbidden=(secret,))

    assert secret not in report.model_dump_json()
    assert report.status == "failed"
