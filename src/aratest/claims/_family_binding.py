"""The binding of a claim to an experiment family, as task data."""

from __future__ import annotations

from pydantic import BaseModel, Field

from aratest.claims._json import FiniteJsonObject
from aratest.claims._text import NonEmptyText


class FamilyBinding(BaseModel, frozen=True, extra="forbid"):
    """Which experiment family can produce cases for a claim, and with which parameters.

    A binding is task data, not an executable generator: it names a family by
    `family_id` and `version` and carries the family's `params` as JSON data.
    Whether a family with that identity is installed, and whether the
    parameters validate against it, is decided where families are registered,
    not here.
    """

    family_id: NonEmptyText
    version: NonEmptyText
    params: FiniteJsonObject = Field(default_factory=dict)
