"""The generative relations: claims decided from runs an experiment produced.

Five relations, each installed under `aratest.relations` by its kind:

- `invariant` (`INVARIANT`, over `RunBatch`): varying a nuisance factor leaves
  a statistic of the runs in a band or within a tolerance;
- `monotonic` (`MONOTONIC`, over `RunBatch`): the metric moves one way along
  a swept setting;
- `threshold` (`THRESHOLD`, over `NullBatch`): under an imposed null the
  rate stays in a band, beside a positive control;
- `differential` (`DIFFERENTIAL`, over `RunPair`): substituting one value
  moves the metric by at least a declared effect;
- `equivalence` (`EQUIVALENCE`, over `RunPair`): substituting one value
  changes a paired rate by less than a margin, judged by an exact interval.

Each is a commutative monoid over exact (`Fraction`) accumulators, and each
reads its controls through one shared gate.

Names are loaded on first access (PEP 562), so routing one kind imports only
that relation's module, and a relation's source digest covers only its own
module and the helpers it imports. The map holds module names as strings: a
static import, even inside `__getattr__`, would join every relation's digest
closure.
"""

from collections.abc import Mapping
from importlib import import_module
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from aratest.catalog.generative._common import (
        Band,
        ControlRequirement,
        PairedShift,
        PooledCountWithin,
        Reproduces,
        ValueWithin,
    )
    from aratest.catalog.generative._differential import (
        DIFFERENTIAL,
        Differential,
        DifferentialDomain,
    )
    from aratest.catalog.generative._equivalence import (
        EQUIVALENCE,
        Equivalence,
        EquivalenceDomain,
    )
    from aratest.catalog.generative._exact_interval import (
        IntervalNumericalError,
        clopper_pearson,
    )
    from aratest.catalog.generative._invariant import (
        INVARIANT,
        Invariant,
        InvariantDomain,
        InvariantStatistic,
    )
    from aratest.catalog.generative._monotonic import (
        MONOTONIC,
        MonotoneDirection,
        Monotonic,
        MonotonicDomain,
    )
    from aratest.catalog.generative._threshold import (
        THRESHOLD,
        Threshold,
        ThresholdDomain,
    )

__all__ = [
    "DIFFERENTIAL",
    "EQUIVALENCE",
    "INVARIANT",
    "MONOTONIC",
    "THRESHOLD",
    "Band",
    "ControlRequirement",
    "Differential",
    "DifferentialDomain",
    "Equivalence",
    "EquivalenceDomain",
    "IntervalNumericalError",
    "Invariant",
    "InvariantDomain",
    "InvariantStatistic",
    "MonotoneDirection",
    "Monotonic",
    "MonotonicDomain",
    "PairedShift",
    "PooledCountWithin",
    "Reproduces",
    "Threshold",
    "ThresholdDomain",
    "ValueWithin",
    "clopper_pearson",
]

_COMMON: Final[str] = "aratest.catalog.generative._common"
_DIFFERENTIAL: Final[str] = "aratest.catalog.generative._differential"
_EQUIVALENCE: Final[str] = "aratest.catalog.generative._equivalence"
_INTERVAL: Final[str] = "aratest.catalog.generative._exact_interval"
_INVARIANT: Final[str] = "aratest.catalog.generative._invariant"
_MONOTONIC: Final[str] = "aratest.catalog.generative._monotonic"
_THRESHOLD: Final[str] = "aratest.catalog.generative._threshold"

_LAZY_EXPORTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "Band": _COMMON,
        "ControlRequirement": _COMMON,
        "PairedShift": _COMMON,
        "PooledCountWithin": _COMMON,
        "Reproduces": _COMMON,
        "ValueWithin": _COMMON,
        "DIFFERENTIAL": _DIFFERENTIAL,
        "Differential": _DIFFERENTIAL,
        "DifferentialDomain": _DIFFERENTIAL,
        "EQUIVALENCE": _EQUIVALENCE,
        "Equivalence": _EQUIVALENCE,
        "EquivalenceDomain": _EQUIVALENCE,
        "IntervalNumericalError": _INTERVAL,
        "clopper_pearson": _INTERVAL,
        "INVARIANT": _INVARIANT,
        "Invariant": _INVARIANT,
        "InvariantDomain": _INVARIANT,
        "InvariantStatistic": _INVARIANT,
        "MONOTONIC": _MONOTONIC,
        "MonotoneDirection": _MONOTONIC,
        "Monotonic": _MONOTONIC,
        "MonotonicDomain": _MONOTONIC,
        "THRESHOLD": _THRESHOLD,
        "Threshold": _THRESHOLD,
        "ThresholdDomain": _THRESHOLD,
    }
)


def __getattr__(name: str) -> object:
    """Import the module that defines a lazily exported `name` on first access."""

    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
