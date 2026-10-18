"""The catalog experiment families: four prompts, as data, with their parameters and cases.

Each family is a Markdown instruction shipped in this package, followed by the
shared report rules, a params model a `spec.yaml` binding validates against,
and the catalog case model its report's cases hold:

| Family | Case model | Relations that read its cases |
|---|---|---|
| `seed_resampling` | `RunBatch` | `invariant`, `monotonic` |
| `order_permutation` | `RunBatch` | `invariant`, `monotonic` |
| `null_calibration` | `NullBatch` | `threshold` |
| `config_substitution` | `RunPair` | `differential`, `equivalence` |

The table lists case-type compatibility. `order_permutation` is intended
for order invariance; pairing it with `monotonic` still requires a scientific
justification even though both use `RunBatch`.

`order_permutation` covers rows reordered by transforming the data and rows
reordered through a manifest the artifact reads. Each family is installed
under `aratest.families` with its `family_id` as the entry name, at version
`"1"`. A decline is the agent's typed `not_admitted` report, so admission is
an instruction here, not code.

The descriptors import `aratest.experiments`, which the rest of the
catalog may not; the nested `ruff.toml` allows it here only. No relation
imports this package, so the prompts are outside every relation's source
digest.
"""

from importlib.resources import files
from typing import Final

from pydantic import BaseModel

from aratest.catalog.cases import NullBatch, RunBatch, RunPair
from aratest.catalog.families._params import (
    ConfigSubstitutionParams,
    ControlRequest,
    NullCalibrationParams,
    OrderPermutationParams,
    OrderScope,
    SeedResamplingParams,
)
from aratest.experiments import ExperimentFamily

__all__ = [
    "CONFIG_SUBSTITUTION",
    "FAMILY_VERSION",
    "NULL_CALIBRATION",
    "ORDER_PERMUTATION",
    "SEED_RESAMPLING",
    "ConfigSubstitutionParams",
    "ControlRequest",
    "NullCalibrationParams",
    "OrderPermutationParams",
    "OrderScope",
    "SeedResamplingParams",
]

FAMILY_VERSION: Final[str] = "1"
"""The version of every catalog family in this release."""

_REPORT_RULES: Final[str] = "_report_rules.md"


def _resource(name: str) -> str:
    return files(__package__).joinpath(name).read_text(encoding="utf-8")


def _family(
    family_id: str, *, params_model: type[BaseModel], case_model: type[BaseModel]
) -> ExperimentFamily:
    """The family whose instruction is `<family_id>.md` followed by the shared report rules."""

    instruction = (
        f"{_resource(f'{family_id}.md').rstrip()}\n\n{_resource(_REPORT_RULES).rstrip()}\n"
    )
    return ExperimentFamily.define(
        family_id=family_id,
        version=FAMILY_VERSION,
        instruction=instruction,
        params_model=params_model,
        case_model=case_model,
    )


SEED_RESAMPLING: Final[ExperimentFamily] = _family(
    "seed_resampling", params_model=SeedResamplingParams, case_model=RunBatch
)
"""Rerun the claimed configuration under other random seeds."""

ORDER_PERMUTATION: Final[ExperimentFamily] = _family(
    "order_permutation", params_model=OrderPermutationParams, case_model=RunBatch
)
"""Present the same rows in permuted orders, by data transformation or manifest."""

NULL_CALIBRATION: Final[ExperimentFamily] = _family(
    "null_calibration", params_model=NullCalibrationParams, case_model=NullBatch
)
"""Run a hypothesis test under an imposed null beside positive controls."""

CONFIG_SUBSTITUTION: Final[ExperimentFamily] = _family(
    "config_substitution", params_model=ConfigSubstitutionParams, case_model=RunPair
)
"""Substitute one configuration value on matched pairing units."""
