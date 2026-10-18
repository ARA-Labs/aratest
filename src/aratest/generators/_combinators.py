"""`one_of` and `frequency`: choose one component generator per call, then run only it.

Selection is deterministic smooth weighted round-robin. Every call adds each
component's weight to its current value, selects the largest current value
(the lowest position on ties), and subtracts the total weight from the
selected one. Over every `sum(weights)` consecutive calls, component `i` is
selected exactly `weights[i]` times.

The schedule depends only on the weights and the number of calls. Selection
happens before generation and is never undone: when the selected component
raises, the exception propagates unchanged and the next call continues the
schedule. There is no retry and no fallback to another component, since a
fallback would hide the failure and run work nobody selected.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

from pydantic import BaseModel

from aratest.claims import CaseBatch
from aratest.generators._errors import GeneratorCompositionError
from aratest.generators._protocol import Generator


def checked_weights(weights: Sequence[object]) -> tuple[int, ...]:
    """The weights as a tuple, once each is a positive `int`.

    Raise `ValueError` naming the position and value of the first weight that
    is not an `int` (a `bool` or an integral float is not one), or is zero or
    negative, and when there are no weights at all.
    """

    if not weights:
        raise ValueError("a combinator needs at least one weighted component")
    checked: list[int] = []
    for position, weight in enumerate(weights):
        if type(weight) is not int or weight <= 0:
            raise ValueError(
                f"weight {position} is {weight!r}; every weight must be a positive int"
            )
        checked.append(weight)
    return tuple(checked)


def weighted_round_robin_step(
    weights: Sequence[int], current: Sequence[int]
) -> tuple[int, tuple[int, ...]]:
    """One smooth weighted round-robin selection: the selected position and the advanced state.

    `weights` are positive integers, as `checked_weights` returns them, and
    `current` holds one integer per weight, all 0 before the first selection.
    """

    if len(weights) != len(current):
        raise ValueError(f"{len(weights)} weights but {len(current)} current values")
    raised = [value + weight for value, weight in zip(current, weights, strict=True)]
    # `max` keeps the first of equal maxima, so ties go to the lowest position.
    selected = max(range(len(raised)), key=raised.__getitem__)
    raised[selected] -= sum(weights)
    return selected, tuple(raised)


class _Weighted[C: BaseModel]:
    """A generator that runs one weighted component per `generate()` call.

    `case_model` is a plain instance attribute, so this class satisfies
    `Generator[C]` with `C` invariant.
    """

    case_model: type[C]

    def __init__(self, components: Sequence[tuple[int, Generator[C]]]) -> None:
        self._weights = checked_weights([weight for weight, _ in components])
        self._components: tuple[Generator[C], ...] = tuple(generator for _, generator in components)
        expected = self._components[0].case_model
        for position, generator in enumerate(self._components):
            if generator.case_model is not expected:
                raise GeneratorCompositionError(expected, generator.case_model, position)
        self.case_model = expected
        self._current: tuple[int, ...] = (0,) * len(self._weights)
        self._lock = threading.Lock()

    def generate(self) -> CaseBatch[C]:
        """Select the next component and return its batch unchanged.

        The selection is committed before the component runs, and the
        component runs outside the lock.
        """

        with self._lock:
            selected, self._current = weighted_round_robin_step(self._weights, self._current)
        return self._components[selected].generate()


def one_of[C: BaseModel](first: Generator[C], /, *rest: Generator[C]) -> Generator[C]:
    """A generator that runs its components in turn, one per `generate()` call.

    It is `frequency` with every weight 1: call `k` (from 0) runs component
    `k % n`. Raise `GeneratorCompositionError` when the components produce
    different case models. No component runs until `generate()` is called.
    """

    return _Weighted([(1, first), *((1, generator) for generator in rest)])


def frequency[C: BaseModel](
    first: tuple[int, Generator[C]], /, *rest: tuple[int, Generator[C]]
) -> Generator[C]:
    """A generator that runs component `i` in `weight_i` of every `sum(weights)` calls.

    Each `generate()` call selects exactly one component by smooth weighted
    round-robin and returns that component's batch unchanged, coverage
    included. Raise `ValueError` for a weight that is not a positive `int`
    and `GeneratorCompositionError` when the components produce different
    case models. No component runs until `generate()` is called.
    """

    return _Weighted([first, *rest])
