"""Opt-in source components retain raw evidence and reject ambiguous mappings."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from aratest.ara import EvidenceMap, EvidenceMapError, Labels, read_measurements


def test_explicit_components_preserve_numbers_precision_and_raw_sources() -> None:
    text = (
        "| Arm | Value |\n|---|---|\n"
        "| peak | up to 4.7\N{MULTIPLICATION SIGN} |\n"
        "| capacity | up to 2.6\N{MULTIPLICATION SIGN} higher |\n"
        "| savings | up to 61% |\n"
        "| selected | **89.98 (68.53%)** |\n"
    )
    path = "evidence/tables/summary.md"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "primary"},
                "projections": [
                    {
                        "where": {"Arm": arm},
                        "metric": metric,
                        "at": {"arm": arm},
                        "source": {"kind": kind},
                    }
                    for arm, metric, kind in (
                        ("peak", "speedup", "qualified_scalar"),
                        ("capacity", "capacity", "qualified_scalar"),
                        ("savings", "savings", "qualified_scalar"),
                        ("selected", "ratio", "parenthetical_percentage"),
                    )
                ],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text(text)
        result = read_measurements(root, evidence, Labels())
    values = {m.metric: m for m in result.measurements.measurements}
    assert {key: (m.value, m.precision) for key, m in values.items()} == {
        "speedup": (4.7, 0.1),
        "capacity": (2.6, 0.1),
        "savings": (61.0, 1.0),
        "primary": (89.98, 0.01),
        "ratio": (68.53, 0.01),
    }
    assert values["ratio"].source.raw == "**89.98 (68.53%)**"
    assert values["speedup"].source.raw == "up to 4.7\N{MULTIPLICATION SIGN}"
    assert values["capacity"].source.line == 4
    assert not any(m.approximate for m in values.values())
    assert result.skipped[0].count == 0


def test_numeric_key_projection_uses_source_role_and_deduplicates_row_selection() -> None:
    path = "evidence/tables/axis.md"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"axis": "column"},
                "projections": [
                    {
                        "where": {},
                        "metric": "accuracy",
                        "at": {"model": "CLIP"},
                        "source": {
                            "kind": "numeric_axis",
                            "axis": "CLIP",
                            "column": 0,
                            "role": "measurement",
                            "unit": "percent",
                        },
                    }
                ],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text("| CLIP | A | B |\n|---|---|---|\n| **64.5** | 61.1 | 63.4 ↑2.3 |\n")
        result = read_measurements(root, evidence, Labels())
    selected = result.measurements.select("accuracy", {"model": "CLIP"})
    assert len(selected) == 1
    assert (selected[0].value, selected[0].precision) == (64.5, 0.1)
    assert selected[0].source.raw == "**64.5**"
    assert selected[0].source.line == 3
    assert len(result.measurements.measurements) == 3


def test_qualifications_apply_globally_without_requiring_axes_in_other_blocks() -> None:
    path = "evidence/tables/mixed.md"
    text = (
        "| Stage | Approximate score |\n|---|---|\n| first | 20.6 |\n\n"
        "| Agent | Score |\n|---|---|\n| other | ~0.2 |\n"
    )
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"axis": "column"},
                "qualifications": [
                    {
                        "where": {"Stage": "first"},
                        "qualification": {
                            "kind": "approximate",
                            "line": 1,
                            "quote": "Approximate score",
                        },
                    }
                ],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text(text)
        result = read_measurements(root, evidence, Labels())
    first, other = result.measurements.measurements
    assert first.approximate and other.approximate
    assert first.precision == 0.1
    assert first.source.qualifications[0].quote == "Approximate score"
    assert first.source.qualifications[0].line == 1
    assert other.source.qualifications == ()


def test_counts_opt_in_preserves_original_column_and_plain_scalars() -> None:
    path = "evidence/tables/counts.md"
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text(
            "| Target | A | B |\n|---|---|---|\n| first | 0 / 25 | 2 / 25 |\n| mean | 0% | 8.0% |\n"
        )
        plain = read_measurements(
            root,
            EvidenceMap.model_validate(
                {path: {"metric": {"name": "success"}, "axes": {"column": "model"}}}
            ),
            Labels(),
        )
        result = read_measurements(
            root,
            EvidenceMap.model_validate(
                {
                    path: {
                        "metric": {"name": "success"},
                        "axes": {"column": "model"},
                        "include_counts": True,
                    }
                }
            ),
            Labels(),
        )
    assert result.measurements.measurements == plain.measurements.measurements
    assert plain.measurements.counts == ()
    assert plain.skipped[0].count == 2
    assert result.skipped[0].count == 0
    assert [
        (c.numerator, c.denominator, c.column, c.source.raw) for c in result.measurements.counts
    ] == [(0, 25, 1, "0 / 25"), (2, 25, 2, "2 / 25")]
    assert len(result.measurements.select_counts("success", {"model": "A"})) == 1


def _arm_table(raw: str) -> str:
    return f"| Arm | Value |\n|---|---|\n| A | {raw} |\n"


def _key_table(raw: str) -> str:
    return f"| CLIP | A |\n|---|---|\n| {raw} | 61.1 |\n"


def _numeric_axis(axis: str, column: int) -> dict[str, object]:
    return {
        "kind": "numeric_axis",
        "axis": axis,
        "column": column,
        "role": "measurement",
        "unit": "percent",
    }


@pytest.mark.parametrize(
    ("source", "text"),
    [
        # A qualified scalar is one number with an optional qualifier, never a
        # number picked out of arbitrary text.
        *(
            ({"kind": "qualified_scalar"}, _arm_table(raw))
            for raw in (
                "model4.7",
                "4.7\N{MULTIPLICATION SIGN} prose",
                "1.4\N{MULTIPLICATION SIGN} actual / 2.3\N{MULTIPLICATION SIGN} ideal",
                "4.7 (other)",
                "4.7 ± 0.1",
            )
        ),
        # A numeric axis needs a numeric key cell in the named key column.
        (_numeric_axis("CLIP", 0), _key_table("model64.5")),
        (_numeric_axis("CLIP", 1), _key_table("64.5")),
        (_numeric_axis("Unknown", 0), _key_table("64.5")),
        # The secondary component is one complete parenthesized percentage.
        *(
            ({"kind": "parenthetical_percentage"}, _arm_table(raw))
            for raw in (
                "89.98 (ratio68.53%)",
                "89.98 (68.53)",
                "89.98 (68.53% extra)",
                "89.98 ((68.53%))",
            )
        ),
        # An inline code scalar is exactly one code-wrapped number.
        *(
            ({"kind": "inline_code_scalar"}, _arm_table(raw))
            for raw in (
                "0.75",
                "`0.75` official",
                "official `0.75`",
                "`0.75` `0.80`",
                "`0.75 / 0.80`",
                "`0.75 ± 0.01`",
                "`0.75 (75%)`",
                "`0.75 ↑0.01`",
                "`up to 0.75`",
                "`0.75\N{MULTIPLICATION SIGN}`",
                "``0.75`",
                "`model0.75`",
            )
        ),
    ],
)
def test_a_projection_refuses_a_cell_its_source_cannot_read(
    source: dict[str, object], text: str
) -> None:
    path = "evidence/tables/invalid.md"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "old"},
                "projections": [{"where": {}, "metric": "new", "at": {}, "source": source}],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text(text, encoding="utf-8")
        with pytest.raises(EvidenceMapError) as raised:
            read_measurements(root, evidence, Labels())
    assert {problem.reason for problem in raised.value.problems} == {"invalid_projection"}


@pytest.mark.parametrize(
    ("raw", "qualified"),
    [
        ("0 / 0", False),
        ("26 / 25", False),
        ("~0 / 25", False),
        # A count the source marks approximate cannot become an exact observation.
        ("0 / 25", True),
    ],
)
def test_invalid_or_approximate_counts_fail_visibly(raw: str, qualified: bool) -> None:
    path = "evidence/tables/counts.md"
    qualifications = [
        {"where": {}, "qualification": {"kind": "approximate", "line": 1, "quote": "Approximate"}}
    ]
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "count"},
                "include_counts": True,
                "qualifications": qualifications if qualified else [],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text(f"| Arm | Approximate |\n|---|---|\n| A | {raw} |\n", encoding="utf-8")
        with pytest.raises(EvidenceMapError) as raised:
            read_measurements(root, evidence, Labels())
    assert {problem.reason for problem in raised.value.problems} == {"invalid_number"}


@pytest.mark.parametrize(
    "extensions",
    [
        {
            "projections": [
                {
                    "where": {"Unknown": "A"},
                    "metric": "ratio",
                    "at": {},
                    "source": {"kind": "qualified_scalar"},
                }
            ]
        },
        {
            "projections": [
                {
                    "where": {"Arm": "missing"},
                    "metric": "ratio",
                    "at": {},
                    "source": {"kind": "qualified_scalar"},
                }
            ]
        },
        {
            "projections": [
                {"where": {}, "metric": metric, "at": {}, "source": {"kind": "qualified_scalar"}}
                for metric in ("one", "two")
            ]
        },
        {
            "qualifications": [
                {
                    "where": {},
                    "qualification": {
                        "kind": "approximate",
                        "line": 1,
                        "quote": "Absent approximate",
                    },
                }
            ]
        },
        {
            "qualifications": [
                {"where": {}, "qualification": {"kind": "approximate", "line": 1, "quote": "Arm"}}
            ]
        },
        {
            "qualifications": [
                {
                    "where": {"Arm": "absent"},
                    "qualification": {"kind": "approximate", "line": 1, "quote": "Approximate"},
                }
            ]
        },
    ],
)
def test_projection_and_qualification_errors_are_not_silent(extensions: dict[str, object]) -> None:
    path = "evidence/tables/invalid.md"
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text("| Arm | Approximate |\n|---|---|\n| A | 4.7\N{MULTIPLICATION SIGN} |\n")
        evidence = EvidenceMap.model_validate({path: {"metric": {"name": "old"}, **extensions}})
        with pytest.raises(EvidenceMapError):
            read_measurements(root, evidence, Labels())


def test_primary_projection_replaces_instead_of_aliasing_ordinary_scalar() -> None:
    path = "evidence/tables/primary.md"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "old"},
                "projections": [
                    {
                        "where": {},
                        "metric": "Savings",
                        "at": {"arm": "raw"},
                        "source": {"kind": "qualified_scalar"},
                    }
                ],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text("| Arm | Value |\n|---|---|\n| A | 61% |\n")
        result = read_measurements(
            root,
            evidence,
            Labels.model_validate({"metric": {"Savings": "savings"}, "arm": {"raw": "canonical"}}),
        )
    assert len(result.measurements.measurements) == 1
    selected = result.measurements.measurements[0]
    assert selected.metric == "savings"
    assert selected.at == {"arm": "canonical"}
    assert selected.source.raw == "61%"


def test_duplicate_projection_targets_fail_after_label_canonicalization() -> None:
    path = "evidence/tables/duplicates.md"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "old"},
                "projections": [
                    {
                        "where": {"Arm": arm},
                        "metric": "speedup",
                        "at": {"arm": arm},
                        "source": {"kind": "qualified_scalar"},
                    }
                    for arm in ("A", "B")
                ],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text(
            "| Arm | Value |\n|---|---|\n"
            "| A | 1.87\N{MULTIPLICATION SIGN} |\n| B | 1.78\N{MULTIPLICATION SIGN} |\n"
        )
        with pytest.raises(EvidenceMapError) as raised:
            read_measurements(
                root, evidence, Labels.model_validate({"arm": {"A": "same", "B": "same"}})
            )
    assert any(problem.reason == "duplicate_coordinate" for problem in raised.value.problems)


def test_qualification_propagates_to_both_components_without_changing_precision() -> None:
    path = "evidence/tables/qualified.md"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "accuracy"},
                "qualifications": [
                    {
                        "where": {},
                        "qualification": {"kind": "approximate", "line": 1, "quote": "Approximate"},
                    }
                ],
                "projections": [
                    {
                        "where": {},
                        "metric": "ratio",
                        "at": {},
                        "source": {"kind": "parenthetical_percentage"},
                    }
                ],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text("| Arm | Approximate |\n|---|---|\n| A | 89.98 (68.53%) |\n")
        result = read_measurements(root, evidence, Labels())
    assert len(result.measurements.measurements) == 2
    for measurement in result.measurements.measurements:
        assert measurement.approximate
        assert measurement.precision == 0.01
        assert measurement.source.qualifications[0].quote == "Approximate"
        assert measurement.source.raw == "89.98 (68.53%)"


def test_multiple_source_failures_are_aggregated() -> None:
    path = "evidence/tables/errors.md"
    evidence = EvidenceMap.model_validate(
        {
            path: {
                "metric": {"name": "old"},
                "include_counts": True,
                "qualifications": [
                    {
                        "where": {"Arm": "absent"},
                        "qualification": {
                            "kind": "approximate",
                            "line": 100,
                            "quote": "Approximate",
                        },
                    }
                ],
                "projections": [
                    {
                        "where": {"Arm": "bad"},
                        "metric": "ratio",
                        "at": {},
                        "source": {"kind": "qualified_scalar"},
                    }
                ],
            }
        }
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_text("| Arm | Value |\n|---|---|\n| bad | model64 |\n| count | 2 / 1 |\n")
        with pytest.raises(EvidenceMapError) as raised:
            read_measurements(root, evidence, Labels())
    assert {problem.reason for problem in raised.value.problems} == {
        "invalid_qualification",
        "unmatched_selector",
        "invalid_projection",
        "invalid_number",
    }


def test_an_evidence_map_without_opt_ins_serializes_without_them() -> None:
    original = {
        "evidence/tables/old.md": {
            "metric": {"name": "accuracy"},
            "axes": {},
            "at": {},
        }
    }
    assert EvidenceMap.model_validate(original).model_dump(mode="json") == original
