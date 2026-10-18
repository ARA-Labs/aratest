"""The catalog case models: one experiment's runs, controls included.

A case holds everything a relation needs to decide it on its own: the runs of
each arm, every control's runs, and the identities that pair runs across
arms. A batch can therefore hold several experiments.

Every run keeps its slot: a run that produced no value carries an `error`
instead, so a relation sees the failure rather than a shorter arm. Runs are
identified explicitly by `run_id`, and paired by `(unit, repetition)`; two
runs with equal values are still two observations.

Setting values keep their JSON scalar type. A boolean, a string, and a number
are never equal to one another, so `true`, `"1"`, and `1` are three
different settings; `1` and `1.0` are the same number.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Annotated, ClassVar, Final, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

from aratest.claims import SchemaRef

_HEX_DIGITS: Final[frozenset[str]] = frozenset("0123456789abcdef")
_SHA256_LENGTH: Final[int] = 64


def _require_nonblank(value: str) -> str:
    if value.strip() == "":
        raise ValueError("must not be blank")
    return value


def _require_sha256(value: str) -> str:
    if len(value) != _SHA256_LENGTH or not set(value) <= _HEX_DIGITS:
        raise ValueError("must be a SHA-256 digest: 64 lowercase hexadecimal digits")
    return value


type Text = Annotated[StrictStr, AfterValidator(_require_nonblank)]
"""Nonblank text: an opaque identifier or a message."""

type FiniteNumber = Annotated[float, Field(strict=True, allow_inf_nan=False)]
"""A finite JSON number; an integer is read as a float, a boolean is refused."""

type SettingValue = StrictStr | StrictBool | StrictInt | FiniteNumber
"""One JSON scalar a run sets, kept as the type it was written with."""

type Sha256 = Annotated[StrictStr, AfterValidator(_require_sha256)]
"""A SHA-256 digest as 64 lowercase hexadecimal digits."""

type _ScalarKind = Literal["string", "boolean", "number"]


def scalar_key(value: SettingValue) -> tuple[_ScalarKind, str | bool | float]:
    """`value` under the setting comparison: its JSON kind, then the value.

    Booleans, strings, and numbers never compare equal across kinds, unlike
    in Python, where `True == 1`. Integers and floats are both numbers and
    compare by value.
    """

    if isinstance(value, bool):
        return ("boolean", value)
    if isinstance(value, str):
        return ("string", value)
    return ("number", value)


def setting_key(
    setting: Mapping[str, SettingValue],
) -> tuple[tuple[str, tuple[_ScalarKind, str | bool | float]], ...]:
    """A whole setting under the setting comparison, independent of key order."""

    return tuple(sorted((name, scalar_key(value)) for name, value in setting.items()))


def _unit_key(unit: SettingValue | None) -> tuple[_ScalarKind, str | bool | float] | None:
    return None if unit is None else scalar_key(unit)


class Run(BaseModel, frozen=True, extra="forbid"):
    """One run of an experiment: what it set, and the metric it produced or why it did not.

    A run has exactly one of `value` and `error`. `samples` are the
    per-repetition outcomes inside the run, when a property reads them, and
    `sample_ids` names each sample, in the same order; both need a value.
    `evidence_digest` is the SHA-256 of the committed per-sample records the
    run's samples came from: it lets a reader inspect them, and is not a
    pairing key.
    """

    run_id: Text
    repetition: Annotated[StrictInt, Field(ge=0)] = 0
    unit: SettingValue | None = None
    setting: dict[Text, SettingValue] = Field(default_factory=dict)
    value: FiniteNumber | None = None
    samples: tuple[FiniteNumber, ...] = ()
    sample_ids: tuple[Text, ...] = ()
    evidence_digest: Sha256 | None = None
    error: Text | None = None

    @model_validator(mode="after")
    def _one_outcome(self) -> Run:
        if (self.value is None) == (self.error is None):
            raise ValueError(f"run {self.run_id!r} must have exactly one of a value and an error")
        if self.value is None and (self.samples or self.sample_ids or self.evidence_digest):
            raise ValueError(
                f"run {self.run_id!r} failed, so it carries no samples, sample IDs, or digest"
            )
        if len(self.sample_ids) != len(self.samples):
            raise ValueError(
                f"run {self.run_id!r} has {len(self.samples)} samples "
                f"but {len(self.sample_ids)} sample IDs"
            )
        _require_unique(self.sample_ids, f"run {self.run_id!r}: sample ID")
        return self

    @property
    def pairing_key(self) -> tuple[tuple[_ScalarKind, str | bool | float] | None, int]:
        """The `(unit, repetition)` key this run pairs on across arms."""

        return (_unit_key(self.unit), self.repetition)


class ControlRuns(BaseModel, frozen=True, extra="forbid"):
    """The runs of one control, judged inside the case beside the arms it controls."""

    control_id: Text
    runs: Annotated[tuple[Run, ...], Field(min_length=1)]


def _require_unique(items: Iterable[object], what: str) -> None:
    seen: set[object] = set()
    for item in items:
        if item in seen:
            raise ValueError(f"{what} {item!r} appears twice")
        seen.add(item)


def _check_controls(runs: Iterable[Run], controls: tuple[ControlRuns, ...]) -> None:
    """Run IDs are unique across `runs` and every control; control IDs are unique."""

    _require_unique((control.control_id for control in controls), "control ID")
    every = [*runs, *(run for control in controls for run in control.runs)]
    _require_unique((run.run_id for run in every), "run ID")
    for control in controls:
        _require_unique_slots(control.runs, f"control {control.control_id!r}")


def _require_unique_slots(runs: Iterable[Run], arm: str) -> None:
    """No two runs of `arm` share a unit, a repetition, and a setting."""

    seen: set[object] = set()
    for run in runs:
        slot = (run.pairing_key, setting_key(run.setting))
        if slot in seen:
            raise ValueError(
                f"{arm} has two runs for unit {run.unit!r}, repetition {run.repetition}, "
                f"and setting {run.setting!r}"
            )
        seen.add(slot)


class RunBatch(BaseModel, frozen=True, extra="forbid"):
    """One experiment that reruns a configuration and varies it.

    `reference` is the unperturbed configuration as rerun, one run per
    `(unit, repetition)`. `treatment` holds the varied runs: several
    treatment settings may pair with one reference run, but each
    `(unit, repetition, setting)` appears once.
    """

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="aratest.run-batch", version="1")

    metric: Text
    reference: Annotated[tuple[Run, ...], Field(min_length=1)]
    treatment: Annotated[tuple[Run, ...], Field(min_length=1)]
    controls: tuple[ControlRuns, ...] = ()

    @model_validator(mode="after")
    def _identities(self) -> RunBatch:
        _check_controls((*self.reference, *self.treatment), self.controls)
        _require_unique((run.pairing_key for run in self.reference), "reference unit/repetition")
        _require_unique_slots(self.treatment, "treatment")
        return self


class UnitPair(BaseModel, frozen=True, extra="forbid"):
    """The baseline and substituted runs of one pairing unit and repetition."""

    unit: SettingValue
    baseline: Run
    substituted: Run


class RunPair(BaseModel, frozen=True, extra="forbid"):
    """One experiment that substitutes one factor's value and pairs the runs by unit.

    Every pair's two runs carry the pair's unit, one repetition, and their
    arm's value of `factor` in their setting. When both runs of a pair
    succeeded and either has samples, both carry the same sample IDs in the
    same order, so per-sample outcomes compare like with like.
    """

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="aratest.run-pair", version="1")

    metric: Text
    factor: Text
    baseline_value: SettingValue
    substituted_value: SettingValue
    pairs: Annotated[tuple[UnitPair, ...], Field(min_length=1)]
    controls: tuple[ControlRuns, ...] = ()

    @model_validator(mode="after")
    def _pairing(self) -> RunPair:
        if scalar_key(self.baseline_value) == scalar_key(self.substituted_value):
            raise ValueError(
                f"the substituted value {self.substituted_value!r} of {self.factor!r} "
                f"equals the baseline value {self.baseline_value!r}"
            )
        _check_controls(
            (run for pair in self.pairs for run in (pair.baseline, pair.substituted)),
            self.controls,
        )
        keys: set[object] = set()
        for pair in self.pairs:
            self._check_pair(pair)
            key = pair.baseline.pairing_key
            if key in keys:
                raise ValueError(
                    f"unit {pair.unit!r}, repetition {pair.baseline.repetition} is paired twice"
                )
            keys.add(key)
        return self

    def _check_pair(self, pair: UnitPair) -> None:
        arms = (
            ("baseline", pair.baseline, self.baseline_value),
            ("substituted", pair.substituted, self.substituted_value),
        )
        for arm, run, level in arms:
            if _unit_key(run.unit) != scalar_key(pair.unit):
                raise ValueError(
                    f"{arm} run {run.run_id!r} has unit {run.unit!r}, "
                    f"but its pair's unit is {pair.unit!r}"
                )
            declared = run.setting.get(self.factor)
            if declared is None or scalar_key(declared) != scalar_key(level):
                raise ValueError(
                    f"{arm} run {run.run_id!r} sets {self.factor!r} to {declared!r}, not {level!r}"
                )
        if pair.baseline.repetition != pair.substituted.repetition:
            raise ValueError(
                f"runs {pair.baseline.run_id!r} and {pair.substituted.run_id!r} of unit "
                f"{pair.unit!r} have repetitions {pair.baseline.repetition} and "
                f"{pair.substituted.repetition}"
            )
        both_succeeded = pair.baseline.error is None and pair.substituted.error is None
        sampled = pair.baseline.samples or pair.substituted.samples
        if both_succeeded and sampled and pair.baseline.sample_ids != pair.substituted.sample_ids:
            raise ValueError(
                f"runs {pair.baseline.run_id!r} and {pair.substituted.run_id!r} of unit "
                f"{pair.unit!r} do not carry the same sample IDs in the same order"
            )


class NullBatch(BaseModel, frozen=True, extra="forbid"):
    """One calibration experiment: runs under a null setting, with at least one control.

    `null_runs` set `null_factor` to `null_level`, where the property expects
    no effect. A calibration test needs a positive control, so `controls` is
    nonempty.
    """

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="aratest.null-batch", version="1")

    metric: Text
    null_factor: Text
    null_level: SettingValue
    null_runs: Annotated[tuple[Run, ...], Field(min_length=1)]
    controls: Annotated[tuple[ControlRuns, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _identities(self) -> NullBatch:
        _check_controls(self.null_runs, self.controls)
        _require_unique_slots(self.null_runs, "null runs")
        return self
