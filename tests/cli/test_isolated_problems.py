"""`aratest test` checks the claims an invalid declaration or evidence entry does not touch.

Each test writes a real ARA into its own temporary directory and runs the
real command.
"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NamedTuple

import pytest
import yaml
from pydantic import JsonValue
from typer.testing import CliRunner

from aratest.cli.app import app

type Json = dict[str, JsonValue]


class Result(NamedTuple):
    """What one run of the command printed, and its exit code."""

    exit_code: int
    stdout: str
    stderr: str


_ACC = "evidence/tables/acc.md"
_F1 = "evidence/tables/f1.md"
_ACC_TABLE = "| Method | A | B |\n|---|---|---|\n| Ours | 80.1 | 81.0 |\n| Base | 70.0 | 71.0 |\n"
_F1_TABLE = "| Method | A | B |\n|---|---|---|\n| Ours | 0.5 | 0.6 |\n| Base | 0.7 | 0.8 |\n"


def _claims_md() -> str:
    return "\n".join(
        f"## {claim_id}: claim\n"
        "- **Statement**: Ours beats Base.\n"
        "- **Status**: supported\n"
        "- **Falsification criteria**: It does not.\n"
        "- **Proof**: [E01]\n"
        "- **Tags**: comparison\n"
        for claim_id in ("C01", "C02", "C03")
    )


def _beats(metric: str, treatment: str = "Ours", baseline: str = "Base") -> Json:
    return {
        "kind": "consistency",
        "metric": metric,
        "comparator": "gt",
        "treatment": {"method": treatment},
        "baseline": {"method": baseline},
        "over": "dataset",
        "in_scope": ["A", "B"],
    }


def _entry(metric: str) -> Json:
    return {"metric": {"name": metric}, "axes": {"Method": "method", "column": "dataset"}}


_HOLDS = _beats("acc")
_VIOLATED = _beats("acc", "Base", "Ours")
# A ratio comparator without its ratio: the relation refuses the domain.
_INVALID: Json = {**_HOLDS, "comparator": "ratio_ge"}


def _spec(claims: list[JsonValue], evidence: Json | None = None) -> str:
    entries = {_ACC: _entry("acc"), _F1: _entry("f1")} if evidence is None else evidence
    return yaml.safe_dump({"format_version": 7, "evidence": entries, "claims": claims})


def _run(root: Path, spec: str, *options: str, claims_md: str | None = None) -> Result:
    files = {
        "logic/claims.md": _claims_md() if claims_md is None else claims_md,
        "aratest/spec.yaml": spec,
        _ACC: _ACC_TABLE,
        _F1: _F1_TABLE,
    }
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    records = ("--records-dir", str(root / "records"))
    ran = CliRunner().invoke(app, ["test", str(root), *records, *options])
    return Result(ran.exit_code, ran.stdout, ran.stderr)


def _claims(result: Result) -> dict[str, Any]:
    return {claim["claim_id"]: claim for claim in json.loads(result.stdout)["claims"]}


@pytest.mark.parametrize(
    "invalid",
    [
        pytest.param({"claim_id": "C02", "properties": [_INVALID]}, id="domain"),
        pytest.param({"claim_id": "C02", "properties": [_INVALID, _HOLDS]}, id="holding-sibling"),
        pytest.param(
            {"claim_id": "C02", "properties": [_VIOLATED, _INVALID]}, id="violated-sibling"
        ),
        pytest.param({"claim_id": "C02", "properties": [_HOLDS, {"metric": "acc"}]}, id="no-kind"),
        pytest.param(
            {"claim_id": "C02", "properties": [_HOLDS, {**_HOLDS, "at": {2019: "x"}}]},
            id="number-as-key",
        ),
        pytest.param({"claim_id": "C02", "properties": []}, id="no-properties"),
        pytest.param({"claim_id": "C02", "properties": [_HOLDS], "note": "x"}, id="extra-key"),
        pytest.param({"claim_id": "C09", "properties": [_HOLDS]}, id="unknown-claim"),
    ],
)
def test_an_invalid_declaration_leaves_only_its_own_claim_undecided(
    invalid: dict[str, JsonValue],
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        spec = _spec(
            [
                {"claim_id": "C01", "properties": [_HOLDS]},
                invalid,
                {"claim_id": "C03", "properties": [_VIOLATED]},
            ]
        )
        result = _run(root, spec, "--format", "json")
        text = _run(root, spec)
        records = list((root / "records").iterdir())

    claims = _claims(result)
    bad = str(invalid["claim_id"])
    assert {claim_id: claim["standing"] for claim_id, claim in claims.items()} == {
        "C01": "holds",
        bad: "undecided",
        "C03": "violated",
    }
    assert claims["C01"]["problems"] == claims["C03"]["problems"] == []
    assert claims[bad]["problems"]
    assert all(item["outcome"]["tag"] == "no_verdict" for item in claims[bad]["properties"])
    assert len(records) == 1  # C03's violation; nothing of the invalid claim was checked
    assert result.exit_code == json.loads(result.stdout)["exit_code"] == text.exit_code == 2
    for problem in claims[bad]["problems"]:
        assert problem in text.stdout
        assert problem in text.stderr


_VALID: Json = {"claim_id": "C01", "properties": [_HOLDS]}


@pytest.mark.parametrize(
    ("spec", "claims_md"),
    [
        pytest.param("claims: [", None, id="bad-yaml"),
        pytest.param(_spec([_VALID]).replace("version: 7", "version: 6"), None, id="version"),
        pytest.param(_spec([_VALID]), _claims_md() * 2, id="unreadable-claims"),
        pytest.param(
            _spec([_VALID, {"claim_id": "C01", "properties": []}]), None, id="duplicate-claim"
        ),
        pytest.param(_spec([_VALID, {"properties": [_HOLDS]}]), None, id="no-claim-id"),
        pytest.param(_spec([_VALID], {_ACC: {"axes": {}}}), None, id="malformed-entry"),
    ],
)
def test_a_file_that_cannot_be_read_decides_nothing(spec: str, claims_md: str | None) -> None:
    with TemporaryDirectory() as directory:
        result = _run(Path(directory), spec, "--format", "json", claims_md=claims_md)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr


def test_an_invalid_evidence_entry_affects_only_the_claims_that_may_need_it() -> None:
    evidence: Json = {
        _ACC: _entry("acc"),
        _F1: {**_entry("f1"), "axes": {"Model": "method", "column": "dataset"}},
    }
    spec = _spec(
        [
            {"claim_id": "C01", "properties": [_HOLDS]},
            {"claim_id": "C02", "properties": [_beats("f1")]},
        ],
        evidence,
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        result = _run(root, spec, "--format", "json")
        text = _run(root, spec)
        only_valid = _run(root, spec, "--claim", "C01")

    claims = _claims(result)
    assert claims["C01"]["standing"] == "holds"
    assert claims["C02"]["standing"] == "undecided"
    outcome = claims["C02"]["properties"][0]["outcome"]
    assert outcome["reason"] == "missing_evidence"
    assert _F1 in outcome["detail"]
    problems = json.loads(result.stdout)["evidence_problems"]
    assert [(problem["path"], problem["reason"]) for problem in problems] == [(_F1, "unknown_axis")]
    assert result.exit_code == text.exit_code == only_valid.exit_code == 2
    assert problems[0]["detail"] in text.stdout
    assert problems[0]["detail"] in text.stderr


def test_an_unselected_invalid_claim_does_not_change_the_exit_code() -> None:
    spec = _spec([_VALID, {"claim_id": "C02", "properties": [_INVALID]}])
    with TemporaryDirectory() as directory:
        root = Path(directory)
        assert _run(root, spec, "--claim", "C01").exit_code == 0
        assert _run(root, spec, "--claim", "C02").exit_code == 2
