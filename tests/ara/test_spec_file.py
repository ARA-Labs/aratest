"""`spec.yaml` v7: the flat on-disk properties round-trip, and malformed files are rejected."""

from __future__ import annotations

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue, ValidationError

from aratest.ara import (
    ClaimSpec,
    EvidenceEntry,
    EvidenceMap,
    MetricName,
    PropertySpec,
    SpecError,
    SpecErrorReason,
    SpecFile,
    parse_spec,
)
from aratest.claims import FamilyBinding, Provenance

_TEXT = st.text(st.characters(codec="utf-8", exclude_categories=("Cs", "Cc")), max_size=8)
_JSON: st.SearchStrategy[JsonValue] = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | _TEXT,
    lambda children: (
        st.lists(children, max_size=3)
        | st.dictionaries(_TEXT | st.just("domain"), children, max_size=3)
    ),
    max_leaves=8,
)
_DOMAINS = st.dictionaries(
    (_TEXT | st.sampled_from(["domain", "metric", "properties"])).filter(lambda key: key != "kind"),
    _JSON,
    max_size=4,
)
_IDS = st.text(st.characters(codec="ascii", categories=("L", "N")), min_size=1, max_size=4)


@st.composite
def _specs(draw: st.DrawFn) -> SpecFile:
    claim_ids = draw(st.lists(_IDS, max_size=3, unique=True))
    claims = tuple(
        ClaimSpec(
            claim_id=claim_id,
            properties=tuple(
                PropertySpec(kind=kind, domain=domain)
                for kind, domain in draw(
                    st.lists(st.tuples(_IDS, _DOMAINS), min_size=1, max_size=3)
                )
            ),
            provenance=draw(st.none() | st.builds(Provenance, author=_IDS, model=st.none() | _IDS)),
            families=tuple(
                draw(
                    st.lists(
                        st.builds(
                            FamilyBinding,
                            family_id=_IDS,
                            version=_IDS,
                            params=st.dictionaries(_TEXT, _JSON, max_size=2),
                        ),
                        max_size=2,
                    )
                )
            ),
        )
        for claim_id in claim_ids
    )
    evidence = EvidenceMap(
        {
            f"evidence/tables/{name}.md": EvidenceEntry(metric=MetricName(name=name))
            for name in draw(st.lists(_IDS, max_size=2, unique=True))
        }
    )
    return SpecFile(format_version=7, evidence=evidence, claims=claims)


@given(spec=_specs())
def test_specs_round_trip_through_flat_yaml(spec: SpecFile) -> None:
    text = yaml.safe_dump(spec.to_document(), allow_unicode=True)

    assert parse_spec(text.encode("utf-8"), "spec.yaml") == spec


@given(domain=_DOMAINS)
def test_a_domain_key_named_domain_is_relation_data(domain: dict[str, JsonValue]) -> None:
    flat = {"kind": "consistency", "domain": {"nested": True}, **domain}
    document = {
        "format_version": 7,
        "evidence": {},
        "claims": [{"claim_id": "C01", "properties": [flat]}],
    }

    spec = parse_spec(yaml.safe_dump(document).encode("utf-8"), "spec.yaml")

    assert isinstance(spec, SpecFile)
    (prop,) = spec.claims[0].properties
    assert prop.kind == "consistency"
    assert prop.domain == {key: value for key, value in flat.items() if key != "kind"}


def test_a_domain_cannot_carry_the_routing_key() -> None:
    with pytest.raises(ValidationError):
        PropertySpec(kind="consistency", domain={"kind": "comparative"})


@given(claim_ids=st.lists(st.sampled_from(["C01", "C02", "C03", "C04"]), min_size=2, max_size=8))
def test_duplicate_claim_ids_are_rejected_with_every_offending_id(claim_ids: list[str]) -> None:
    duplicates = sorted({claim_id for claim_id in claim_ids if claim_ids.count(claim_id) > 1})
    document = {
        "format_version": 7,
        "evidence": {},
        "claims": [
            {"claim_id": claim_id, "properties": [{"kind": "consistency"}]}
            for claim_id in claim_ids
        ],
    }
    data = yaml.safe_dump(document).encode("utf-8")

    if not duplicates:
        assert isinstance(parse_spec(data, "spec.yaml"), SpecFile)
        return
    with pytest.raises(SpecError) as caught:
        parse_spec(data, "spec.yaml")
    assert [problem.claim_ids for problem in caught.value.problems] == [tuple(duplicates)]


_CLAIM = "claims:\n  - claim_id: C01\n    properties:\n      - kind: consistency\n"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (
            f"format_version: 7\nevidence: {{}}\n{_CLAIM}        metric: a\n        metric: b\n",
            "invalid_file",
        ),
        ("format_version: 7\nformat_version: 7\nevidence: {}\n", "invalid_file"),
        ("- format_version: 7\n", "invalid_file"),
        ("", "invalid_file"),
        ("format_version: true\nevidence: {}\n", "invalid_file"),
        ("format_version: '7'\nevidence: {}\n", "invalid_file"),
        ("format_version: 7.0\nevidence: {}\n", "invalid_file"),
        ("evidence: {}\n", "invalid_file"),
        ("format_version: 8\nevidence: {}\n", "unsupported_version"),
        ("format_version: 0\nevidence: {}\n", "unsupported_version"),
        ("format_version: 7\n", "invalid_file"),
        (
            "format_version: 7\nevidence: {}\nclaims:\n  - claim_id: C01\n    properties: []\n",
            "invalid_file",
        ),
        (
            "format_version: 7\nevidence: {}\nclaims:\n  - claim_id: C01\n    properties:\n      - metric: a\n",
            "invalid_file",
        ),
        (f"format_version: 7\nevidence: {{}}\n{_CLAIM}        value: .inf\n", "invalid_file"),
        (f"format_version: 7\nevidence: {{}}\n{_CLAIM}        when: 2026-10-01\n", "invalid_file"),
        ("format_version: 7\nevidence:\n  tables/x.md: {metric: {name: m}}\n", "invalid_file"),
        (b"format_version: 7\nevidence: {}\n\xff\n", "invalid_file"),
    ],
)
def test_malformed_files_are_rejected(text: str | bytes, reason: SpecErrorReason) -> None:
    data = text if isinstance(text, bytes) else text.encode("utf-8")
    with pytest.raises(SpecError) as caught:
        parse_spec(data, "spec.yaml")

    assert {problem.reason for problem in caught.value.problems} == {reason}
