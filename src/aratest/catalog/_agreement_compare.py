"""Compare saved representable values without execution, inferred tolerances or rounding slack."""

from __future__ import annotations

import math
import struct
from collections.abc import Iterator
from fractions import Fraction
from typing import Final, cast

from aratest.catalog._agreement_models import (
    AbsoluteComparison,
    ComparisonCondition,
    ExactComparison,
    RegisteredInput,
    TensorDtype,
    TensorSnapshot,
)

_FORMATS: Final[dict[TensorDtype, str]] = {
    "bool": "<?",
    "int32": "<i",
    "int64": "<q",
    "float32": "<f",
    "float64": "<d",
}


def _values(snapshot: TensorSnapshot) -> Iterator[int | float | bool]:
    for element in struct.iter_unpack(_FORMATS[snapshot.dtype], bytes.fromhex(snapshot.data_hex)):
        yield cast(int | float | bool, element[0])


def _coordinate(index: int, shape: tuple[int, ...]) -> tuple[int, ...]:
    coordinate = []
    for dimension in reversed(shape):
        index, component = divmod(index, dimension)
        coordinate.append(component)
    return tuple(reversed(coordinate))


def compare_outputs(
    member: RegisteredInput,
    candidate: TensorSnapshot,
    reference: TensorSnapshot,
    comparison: ExactComparison | AbsoluteComparison,
) -> tuple[
    ComparisonCondition | None,
    tuple[int, ...] | None,
    int | float | bool | str | None,
    int | float | bool | None,
]:
    """Refuse unusable references, or report the first failed condition, coordinate and values."""
    if reference.shape != member.output_shape or reference.dtype != member.output_dtype:
        raise ValueError("reference output differs from the registered shape or dtype")
    reference_values = tuple(_values(reference))
    if any(isinstance(value, float) and not math.isfinite(value) for value in reference_values):
        raise ValueError("reference output must be finite")
    if candidate.shape != member.output_shape:
        return "shape", None, None, None
    if candidate.dtype != member.output_dtype:
        return "dtype", None, None, None
    tolerance = (
        Fraction(comparison.tolerance) if isinstance(comparison, AbsoluteComparison) else None
    )
    for index, (actual, expected) in enumerate(
        zip(_values(candidate), reference_values, strict=True)
    ):
        if isinstance(actual, float) and not math.isfinite(actual):
            return "value", _coordinate(index, reference.shape), str(actual), expected
        if actual == expected:
            continue
        if tolerance is None or abs(Fraction(actual) - Fraction(expected)) > tolerance:
            return "value", _coordinate(index, reference.shape), actual, expected
    return None, None, None, None
