"""Identifier shapes and heading recognition for ARA records.

`claims.md` uses `C{NN}` ids and `experiments.md` uses `E{NN}` ids: the prefix
letter followed by two or more decimal digits. A "decimal digit" is any
character `str.isdecimal` accepts, so Unicode decimal digits count, exactly as
they did when these shapes were the regular expressions `^C\\d{2,}$` and
`^E\\d{2,}$`. An id check also accepts one trailing newline, as the old `$`
anchor under `re.match` did.
"""

from __future__ import annotations

from typing import Final

_HEADING_SEPARATORS: Final[frozenset[str]] = frozenset("-:\u2013\u2014")


def decimal_run_end(text: str, start: int) -> int:
    """Index just past the run of decimal digits that begins at `start`."""

    end = start
    while end < len(text) and text[end].isdecimal():
        end += 1
    return end


def _has_id_shape(text: str, prefix: str) -> bool:
    body = text.removesuffix("\n")
    return (
        body.startswith(prefix)
        and len(body) >= len(prefix) + 2
        and decimal_run_end(body, len(prefix)) == len(body)
    )


def is_claim_id(text: str) -> bool:
    """Whether `text` has the `C{NN}` claim-id shape."""

    return _has_id_shape(text, "C")


def is_experiment_id(text: str) -> bool:
    """Whether `text` has the `E{NN}` experiment-id shape."""

    return _has_id_shape(text, "E")


def claim_heading_id(line: str) -> str | None:
    """The claim id of a `## C{NN}{sep} title` heading line, else `None`.

    `line` holds no newline. The heading is `##`, one or more spaces or tabs,
    the id, optional spaces or tabs, then a separator: hyphen, colon, en dash,
    or em dash. Only spaces and tabs separate the parts; a newline never does.
    """

    if not line.startswith("##"):
        return None
    start = len(line) - len(line[2:].lstrip(" \t"))
    if start == 2 or not line.startswith("C", start):
        return None
    digits_end = decimal_run_end(line, start + 1)
    if digits_end - (start + 1) < 2:
        return None
    rest = line[digits_end:].lstrip(" \t")
    if not rest or rest[0] not in _HEADING_SEPARATORS:
        return None
    return line[start:digits_end]


def _skip_whitespace(text: str, start: int) -> int:
    end = start
    while end < len(text) and text[end].isspace():
        end += 1
    return end


def _experiment_heading_at(text: str, start: int) -> str | None:
    """The `E{NN}` id of an experiment heading that begins at `start`, else `None`.

    The heading is `##`, whitespace, the id, then either optional whitespace
    and a separator (hyphen, colon, en dash, em dash) or optional whitespace
    and the end of a line. "Whitespace" is any `str.isspace` character,
    newlines included, so `##` on one line followed by `E01: ...` on the next
    is a heading, and so is `## E01` followed by a line that starts with `-`.
    """

    if not text.startswith("##", start):
        return None
    id_start = _skip_whitespace(text, start + 2)
    if id_start == start + 2 or not text.startswith("E", id_start):
        return None
    digits_end = decimal_run_end(text, id_start + 1)
    if digits_end - (id_start + 1) < 2:
        return None
    after = _skip_whitespace(text, digits_end)
    if after < len(text) and text[after] in _HEADING_SEPARATORS:
        return text[id_start:digits_end]
    blank_tail = text[digits_end:after]
    if after == len(text) or "\n" in blank_tail:
        return text[id_start:digits_end]
    return None


def experiment_heading_ids(text: str) -> list[str]:
    """Every `E{NN}` heading id in `text`, in document order.

    A heading starts at the beginning of `text` or just after a `\\n`; see
    `_experiment_heading_at` for its shape.
    """

    ids: list[str] = []
    start = 0
    while True:
        found = _experiment_heading_at(text, start)
        if found is not None:
            ids.append(found)
        newline = text.find("\n", start)
        if newline == -1:
            return ids
        start = newline + 1
