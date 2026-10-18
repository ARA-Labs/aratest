"""A saved check record loads back equal, and a file that is not a record is classified.

Records are built from inline domain and case data models; every file
operation is real, in a `TemporaryDirectory` the test owns.
"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, ClassVar, get_args

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, JsonValue

from aratest.claims import (
    Binding,
    BoundInputs,
    Case,
    CaseBatch,
    CheckRecord,
    Coverage,
    Declaration,
    Holds,
    Inconclusive,
    Measurement,
    NoVerdict,
    NoVerdictReason,
    Outcome,
    PropertyCheck,
    Refinement,
    RelationIdentity,
    SavedBinding,
    SchemaRef,
    SourceRef,
    Spread,
    StatusPolicy,
    Violated,
    Witness,
)
from aratest.records import (
    RecordFormatError,
    RecordVersionError,
    load_record,
    merge_records,
    save_record,
)


class _Operands(BaseModel, frozen=True, extra="forbid"):
    """An inline domain model with a nested JSON field and a default."""

    metric: str
    threshold: float
    options: dict[str, JsonValue] = {"tail": "upper"}


class _Run(BaseModel, frozen=True, extra="forbid"):
    """An inline case model: one run's metric values."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.run", version="1")

    values: tuple[float, ...]


_FINITE = st.floats(allow_nan=False, allow_infinity=False)
_TEXT = st.text(min_size=1, max_size=6).filter(str.strip)
_JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | _FINITE | st.text(max_size=6),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=4), inner),
    max_leaves=8,
)


_OPERANDS = st.builds(
    _Operands,
    metric=_TEXT,
    threshold=_FINITE,
    options=st.dictionaries(st.text(max_size=4), _JSON, max_size=3),
)
_MEASUREMENTS = st.builds(
    Measurement,
    metric=_TEXT,
    at=st.dictionaries(_TEXT, _TEXT, max_size=2),
    value=_FINITE,
    precision=st.floats(min_value=0, allow_infinity=False),
    approximate=st.booleans(),
    spread=st.none()
    | st.builds(
        Spread,
        kind=st.sampled_from(["plus_minus", "std", "stderr"]),
        value=st.floats(min_value=0, allow_infinity=False),
    ),
    source=st.builds(
        SourceRef,
        kind=st.sampled_from(["table", "figure", "text", "run"]),
        path=_TEXT,
        line=st.none() | st.integers(min_value=1),
        raw=st.text(max_size=6),
    ),
)
_POLICIES = st.sampled_from([StatusPolicy.DEFAULT, StatusPolicy(on_violated="refute")])


@st.composite
def _outcomes(draw: st.DrawFn, case_ids: list[str]) -> Outcome:
    """Any outcome; a violation's witnesses are cases of the batch."""

    choices: list[Outcome] = [
        Holds(),
        Inconclusive(),
        NoVerdict(reason=draw(st.sampled_from(get_args(NoVerdictReason)))),
    ]
    if case_ids:
        witnesses = draw(st.lists(st.sampled_from(case_ids), min_size=1, unique=True))
        choices.append(
            Violated(witnesses=tuple(Witness(case_id=i, detail="0.84 < 0.85") for i in witnesses))
        )
    return draw(st.sampled_from(choices))


@st.composite
def _checks(draw: st.DrawFn) -> PropertyCheck:
    """A consistent property check with a nested saved domain, measurements, and any outcome."""

    claim_id = draw(_TEXT)
    operands = draw(_OPERANDS)
    binding = Binding[_Operands, _Run](
        claim_id=claim_id,
        revision=draw(_TEXT),
        domain=operands,
        claim_statement=draw(st.none() | st.text(max_size=12)),
        claim_conditions=draw(st.none() | st.text(max_size=12)),
        measurements=tuple(draw(st.lists(_MEASUREMENTS, max_size=3))),
    )
    case_ids = draw(st.lists(_TEXT, unique=True, max_size=4))
    batch = CaseBatch[_Run](
        schema_ref=_Run.case_schema,
        cases=tuple(
            Case[_Run](case_id=i, value=_Run(values=tuple(draw(st.lists(_FINITE, max_size=3)))))
            for i in case_ids
        ),
        coverage=Coverage(expected=len(case_ids), obtained=len(case_ids), complete=True),
    )
    return PropertyCheck(
        inputs=BoundInputs(
            declaration=Declaration(
                claim_id=claim_id,
                kind="threshold",
                domain=operands.model_dump(mode="json", exclude={"options"}),
            ),
            relation=RelationIdentity(
                kind="threshold", version=draw(_TEXT), source_digest=draw(st.none() | _TEXT)
            ),
            binding=SavedBinding.of(binding),
            case_schema=_Run.case_schema,
        ),
        batch=batch.saved(),
        policy=draw(_POLICIES),
        outcome=draw(_outcomes(case_ids)),
        note=draw(st.text(max_size=12)),
        refinement=draw(st.none() | st.builds(Refinement, label=_TEXT)),
        statistic=draw(st.none() | _FINITE),
    )


@given(checks=st.lists(_checks(), min_size=1, max_size=3))
def test_a_saved_record_loads_back_equal(checks: list[PropertyCheck]) -> None:
    record = CheckRecord(checks=tuple(checks))

    with TemporaryDirectory() as directory:
        path = Path(directory) / "record.json"
        save_record(record, path)
        loaded = load_record(path)

    assert loaded == record
    for saved, original in zip(loaded.checks, record.checks, strict=True):
        assert saved.inputs.binding.domain == original.inputs.binding.domain
        assert [case.case_id for case in saved.batch.cases] == [
            case.case_id for case in original.batch.cases
        ]


@given(first=_checks(), second=_checks())
def test_saving_replaces_a_previous_record(first: PropertyCheck, second: PropertyCheck) -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "record.json"
        save_record(CheckRecord(checks=(first,)), path)
        save_record(CheckRecord(checks=(second,)), path)

        assert load_record(path) == CheckRecord(checks=(second,))
        assert [entry.name for entry in Path(directory).iterdir()] == ["record.json"]


@given(records=st.lists(st.lists(_checks(), min_size=1, max_size=2), min_size=1, max_size=3))
def test_merged_records_keep_every_check_in_argument_order(
    records: list[list[PropertyCheck]],
) -> None:
    parts = [CheckRecord(checks=tuple(checks)) for checks in records]

    merged = merge_records(*parts)

    assert merged.checks == tuple(check for checks in records for check in checks)


def test_saving_into_a_missing_directory_creates_nothing() -> None:
    record = CheckRecord(
        checks=(
            PropertyCheck(
                inputs=BoundInputs(
                    declaration=Declaration(claim_id="C1", kind="threshold", domain={}),
                    relation=RelationIdentity(kind="threshold", version="1"),
                    binding=SavedBinding(claim_id="C1", revision="r1", domain={}),
                    case_schema=_Run.case_schema,
                ),
                batch=CaseBatch[_Run](
                    schema_ref=_Run.case_schema,
                    cases=(),
                    coverage=Coverage(expected=0, obtained=0, complete=True),
                ).saved(),
                policy=StatusPolicy.DEFAULT,
                outcome=Holds(),
            ),
        )
    )
    with TemporaryDirectory() as directory:
        with pytest.raises(FileNotFoundError):
            save_record(record, Path(directory) / "missing" / "record.json")

        assert list(Path(directory).iterdir()) == []


_ABSENT: Any = object()
"""A marker that removes a top-level key from `_record_text`'s record."""


def _record_text(**changes: Any) -> str:
    """A valid record's JSON text with top-level `changes` applied."""

    data: dict[str, Any] = {
        "format_version": 1,
        "checks": [
            {
                "inputs": {
                    "declaration": {"claim_id": "C1", "kind": "threshold", "domain": {}},
                    "relation": {"kind": "threshold", "version": "1"},
                    "binding": {"claim_id": "C1", "revision": "r1", "domain": {}},
                    "case_schema": {"id": "tests.run", "version": "1"},
                },
                "batch": {
                    "schema_ref": {"id": "tests.run", "version": "1"},
                    "cases": [],
                    "coverage": {"expected": 0, "obtained": 0, "complete": True},
                },
                "policy": StatusPolicy.DEFAULT.model_dump(mode="json"),
                "outcome": {"tag": "holds"},
            }
        ],
    }
    data.update(changes)
    return json.dumps({key: value for key, value in data.items() if value is not _ABSENT})


@pytest.mark.parametrize(
    "text",
    [
        b"{",
        b"\xff\xfe not utf-8",
        _record_text()
        .replace('"format_version": 1', '"format_version": 1, "format_version": 1')
        .encode(),
        _record_text().replace('"expected": 0', '"expected": NaN').encode(),
        b"[]",
        b'"record"',
        _record_text(format_version=_ABSENT).encode(),
        _record_text(format_version=True).encode(),
        _record_text(format_version="1").encode(),
        _record_text(format_version=1.0).encode(),
        _record_text(checks=_ABSENT).encode(),
        _record_text(checks=[]).encode(),
    ],
    ids=[
        "invalid-json",
        "not-utf8",
        "duplicate-key",
        "non-finite-constant",
        "array-root",
        "string-root",
        "missing-version",
        "boolean-version",
        "string-version",
        "float-version",
        "missing-checks",
        "no-checks",
    ],
)
def test_a_file_that_is_not_a_record_is_a_format_error(text: bytes) -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "record.json"
        path.write_text(_record_text(), encoding="utf-8")
        assert len(load_record(path).checks) == 1
        path.write_bytes(text)

        with pytest.raises(RecordFormatError) as raised:
            load_record(path)

    assert raised.value.path == path


@pytest.mark.parametrize("version", [0, 2, 99])
def test_an_unsupported_format_version_is_a_version_error(version: int) -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "record.json"
        path.write_text(_record_text(format_version=version, checks="not checked"))

        with pytest.raises(RecordVersionError) as raised:
            load_record(path)

    assert raised.value.found == (version,)


def test_a_missing_record_file_is_not_found() -> None:
    with TemporaryDirectory() as directory, pytest.raises(FileNotFoundError):
        load_record(Path(directory) / "record.json")
