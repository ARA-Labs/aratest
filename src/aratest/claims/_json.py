"""Finite JSON data shared by the claim models.

JSON cannot carry NaN or infinity, and Pydantic's JSON value type accepts
them, so every model that holds JSON data rejects non-finite numbers instead
of letting them become `null` on save.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, JsonValue


def require_finite(value: object, path: str) -> None:
    """Raise `ValueError` at the first non-finite number nested in `value`."""

    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"value at {path} is not finite: {value!r}")
    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError(f"value at {path} is not finite: {value!r}")
    if isinstance(value, Mapping):
        for key, item in value.items():
            require_finite(item, f"{path}.{key}")
    elif isinstance(value, list | tuple | set | frozenset):
        for index, item in enumerate(value):
            require_finite(item, f"{path}[{index}]")


def _finite_object(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    require_finite(value, "$")
    return value


FiniteJsonObject = Annotated[dict[str, JsonValue], AfterValidator(_finite_object)]
"""A JSON object whose numbers are all finite."""


def lossless_json_object(model: BaseModel, what: str) -> dict[str, JsonValue]:
    """`model` as finite JSON data that validates back to an equal model.

    The data is validated back through the model's JSON path, the path a
    saved payload takes on load. Raise `ValueError`, naming `what`, when the
    model holds a non-finite number or a value its JSON form does not restore.
    """

    require_finite(model.model_dump(mode="python", round_trip=True), what)
    text = model.model_dump_json(round_trip=True)
    if type(model).model_validate_json(text) != model:
        raise ValueError(
            f"{what} does not survive a JSON round trip through {type(model).__qualname__}"
        )
    data: dict[str, JsonValue] = json.loads(text)
    return data
