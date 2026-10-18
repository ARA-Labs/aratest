"""Text constraints shared by the claim models."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator


def _require_nonblank(value: str) -> str:
    if value.strip() == "":
        raise ValueError("must not be blank")
    return value


NonEmptyText = Annotated[str, AfterValidator(_require_nonblank)]
"""A string with at least one non-whitespace character.

Identifiers such as claim IDs, kinds, and case IDs are opaque: nothing checks
their shape beyond this.
"""
