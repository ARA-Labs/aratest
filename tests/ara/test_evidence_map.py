"""The evidence map and labels accept what the reader can use and reject the rest."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from aratest.ara import EvidenceMap, Labels

_ENTRY = {"metric": {"name": "acc"}}


def test_the_documented_example_validates() -> None:
    EvidenceMap.model_validate(
        {
            "evidence/tables/table1_main_results.md": {
                "metric": {"axis": "measure"},
                "axes": {"Method": "method", "group": "dataset"},
            },
            "evidence/tables/table5_codegen350m_full.md": {
                "metric": {"name": "pass@1"},
                "axes": {"Method": "method"},
                "at": {"model": "CodeGen-350M"},
            },
            "evidence/figures/fig20_poisson_arrival.md": {"metric": {"name": "latency"}},
            "evidence/results/run1.md": {"metric": {"name": "loss"}},
        }
    )
    Labels.model_validate({"method": {"SEMA (ours)": "SEMA"}, "metric": {"Acc.": "accuracy"}})


@pytest.mark.parametrize(
    "path",
    [
        "/evidence/tables/t.md",
        "evidence\\tables\\t.md",
        "evidence//tables/t.md",
        "./evidence/tables/t.md",
        "evidence/./tables/t.md",
        "evidence/tables/../tables/t.md",
        "evidence/tables/t.md/",
        "evidence/tables/sub/t.md",
        "evidence/claims/t.md",
        "logic/tables/t.md",
        "evidence/tables/t.txt",
        "evidence/tables/.md",
        "evidence/tables/..md",
        " evidence/tables/t.md",
        "evidence/tables/t\x00.md",
    ],
)
def test_noncanonical_or_uncontained_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValidationError):
        EvidenceMap.model_validate({path: _ENTRY})


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({"metric": {"axis": "measure", "name": "acc"}}, id="metric-axis-and-name"),
        pytest.param({"metric": {}}, id="metric-neither"),
        pytest.param({"metric": {"name": " "}}, id="blank-metric"),
        pytest.param({"metric": {"name": "acc "}}, id="untrimmed-metric"),
        pytest.param(
            {"metric": {"name": "acc"}, "axes": {"Method": "method", "Model": "method"}},
            id="two-parsed-axes-renamed-to-one-name",
        ),
        pytest.param(
            {"metric": {"name": "acc"}, "axes": {"Method": "method"}, "at": {"method": "x"}},
            id="at-key-equals-a-renamed-axis",
        ),
        pytest.param(
            {"metric": {"axis": "measure"}, "axes": {"measure": "metric_name"}},
            id="metric-axis-renamed",
        ),
    ],
)
def test_malformed_entries_are_rejected(entry: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        EvidenceMap.model_validate({"evidence/tables/t.md": entry})


@pytest.mark.parametrize(
    "labels",
    [
        pytest.param({"method": {"SEMA (ours)": "SEMA", "SEMA": "Sema"}}, id="chain"),
        pytest.param({"method": {"SEMA": "SEMA"}}, id="self-chain"),
        pytest.param({"method": {"": "SEMA"}}, id="blank-spelling"),
    ],
)
def test_malformed_labels_are_rejected(labels: dict[str, dict[str, str]]) -> None:
    with pytest.raises(ValidationError):
        Labels.model_validate(labels)
