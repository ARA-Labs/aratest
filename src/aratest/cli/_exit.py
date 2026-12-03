"""The exit codes of `aratest test` and `aratest replay`, and how outcomes choose one."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from aratest.claims import ClaimStanding

OK: Final[int] = 0
"""Every checked property holds."""

VIOLATED: Final[int] = 1
"""At least one property is violated."""

USAGE: Final[int] = 2
"""Bad arguments or invalid input files.

`aratest test` also exits with this code when it could check some claims but a
selected claim's declaration or the evidence map is invalid.
"""

ERROR: Final[int] = 3
"""A replay-compatibility error, a record that cannot be written or read, a plugin
that cannot be loaded, or an internal error."""

UNDECIDED: Final[int] = 4
"""Nothing is violated, but some property ended `Inconclusive` or `NoVerdict`, or a
report was `failed` or `declined`."""

NOTHING_CHECKED: Final[int] = 5
"""No selected declared property or replay check exists.

A declared property that cannot run is undecided (4), not absent.
"""


def run_exit_code(standings: Sequence[ClaimStanding]) -> int:
    """The exit code of a run whose claims (or replayed checks) stand as `standings`.

    `VIOLATED` wins over `UNDECIDED`, which wins over `OK`; no standing at
    all is `NOTHING_CHECKED`. Usage and error codes never come from here:
    those abort the command, or override this code, before it is used.
    """

    if not standings:
        return NOTHING_CHECKED
    if "violated" in standings:
        return VIOLATED
    if "undecided" in standings:
        return UNDECIDED
    return OK
