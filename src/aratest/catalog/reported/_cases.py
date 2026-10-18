"""`CellPair`: the one case model of the reported relations."""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel

from aratest.claims import Measurement, SchemaRef


class CellPair(BaseModel, frozen=True, extra="forbid"):
    """Two reported measurements compared by one reported relation.

    `subject` is the side the claim is about (the treatment or subject) and
    `reference` the side it is compared with (the baseline or reference).
    The relation reads every position it needs, such as the `over` value,
    the group, or the baseline name, from the measurements' coordinates.
    """

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="aratest.cell-pair", version="1")

    subject: Measurement
    reference: Measurement
