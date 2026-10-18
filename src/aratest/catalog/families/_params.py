"""The parameters a `spec.yaml` binding gives each catalog experiment family.

A family's parameters say what the experiment must hold fixed and vary, never
the concrete seeds, orders, or units: the agent chooses those, because it
designs the experiment. Every model is frozen, refuses unknown fields, and
requires the canonical `metric` the selected declaration names, so a case
reports exactly that spelling. Counts are strict integers, and settings keep
their JSON scalar type.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StrictBool, StrictInt, model_validator

from aratest.catalog.cases import SettingValue, Text, scalar_key

type AtLeastOne = Annotated[StrictInt, Field(ge=1)]
"""A strict integer of at least one."""


class ControlRequest(BaseModel, frozen=True, extra="forbid"):
    """One control the experiment must run beside its arms.

    `control_id` is the ID the case reports the control's runs under, and
    the ID a relation's control requirement names. `change` describes the
    control intervention in prose for the agent.
    """

    control_id: Text
    change: Text


def _unique_controls(controls: Iterable[ControlRequest], field: str) -> None:
    seen: set[str] = set()
    for control in controls:
        if control.control_id in seen:
            raise ValueError(f"{field}: control {control.control_id!r} is requested twice")
        seen.add(control.control_id)


class SeedResamplingParams(BaseModel, frozen=True, extra="forbid"):
    """Rerun the claimed configuration under `n_seeds` seed settings, the reference included.

    `seed_roles` names the seed streams to vary; empty means every seed the
    code exposes.
    """

    metric: Text
    n_seeds: Annotated[StrictInt, Field(ge=2)]
    repetitions: AtLeastOne = 1
    seed_roles: tuple[Text, ...] = ()
    negative_controls: tuple[ControlRequest, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> SeedResamplingParams:
        if len(set(self.seed_roles)) != len(self.seed_roles):
            raise ValueError("seed_roles: a seed role is named twice")
        _unique_controls(self.negative_controls, "negative_controls")
        return self


OrderScope = Literal["within_partition", "global"]
"""Where rows may move: only inside each partition the artifact uses, or anywhere."""


class OrderPermutationParams(BaseModel, frozen=True, extra="forbid"):
    """Present the same rows in `n_orders` permuted orders beside the original order."""

    metric: Text
    n_orders: AtLeastOne = 1
    scope: OrderScope = "within_partition"
    repetitions: AtLeastOne = 1
    negative_controls: tuple[ControlRequest, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> OrderPermutationParams:
        _unique_controls(self.negative_controls, "negative_controls")
        return self


class NullCalibrationParams(BaseModel, frozen=True, extra="forbid"):
    """Run a hypothesis test under an imposed null, beside at least one positive control.

    `null` describes the intervention in prose; `null_factor` and
    `null_level` are the setting every null run reports, which the
    `threshold` relation matches exactly.
    """

    metric: Text
    null: Text
    null_factor: Text
    null_level: SettingValue
    nuisance_levels: AtLeastOne = 2
    repetitions: AtLeastOne = 1
    positive_controls: Annotated[tuple[ControlRequest, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique(self) -> NullCalibrationParams:
        _unique_controls(self.positive_controls, "positive_controls")
        return self


class ConfigSubstitutionParams(BaseModel, frozen=True, extra="forbid"):
    """Substitute one value of `factor` on `n_units` matched pairing units.

    `baseline` and `substituted` are different JSON scalars under the setting
    comparison: `1` and `1.0` are the same value, `1` and `"1"` are not.
    `record_samples` asks for per-trial binary outcomes with their sample IDs.
    """

    metric: Text
    factor: Text
    baseline: SettingValue
    substituted: SettingValue
    n_units: AtLeastOne
    repetitions: AtLeastOne = 1
    record_samples: StrictBool = False
    controls: tuple[ControlRequest, ...] = ()

    @model_validator(mode="after")
    def _substitutes(self) -> ConfigSubstitutionParams:
        if scalar_key(self.baseline) == scalar_key(self.substituted):
            raise ValueError(
                f"the substituted value {self.substituted!r} of {self.factor!r} "
                "equals the baseline value"
            )
        _unique_controls(self.controls, "controls")
        return self
