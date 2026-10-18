"""A claim's standing: how the outcomes of its declared properties combine."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from aratest.claims._outcomes import Holds, Outcome, Violated

ClaimStanding = Literal["holds", "violated", "undecided"]
"""Where a claim stands once all of its checked properties are combined."""


def claim_standing(outcomes: Sequence[Outcome]) -> ClaimStanding:
    """Combine the outcomes of one claim's properties.

    A claim is `violated` when any property is `Violated`, whatever the
    others say. It `holds` only when there is at least one outcome and every
    one is `Holds`. Anything else, including no outcomes at all, leaves it
    `undecided`: an `Inconclusive` or `NoVerdict` property never lets a claim
    hold. The order of `outcomes` does not matter.
    """

    if any(isinstance(outcome, Violated) for outcome in outcomes):
        return "violated"
    if outcomes and all(isinstance(outcome, Holds) for outcome in outcomes):
        return "holds"
    return "undecided"
