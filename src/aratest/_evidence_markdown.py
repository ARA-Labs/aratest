"""Line-level Markdown parsing shared by the ARA evidence readers.

Pure string helpers with no regular expressions: metadata bullets, headings,
rulers, separator rows, header arrows, table rows, and Evidence Index table
links. `aratest.evidence` builds tables from them.
"""

from __future__ import annotations

_TABLE_LINK_PREFIX: str = "tables/"
_TABLE_LINK_SUFFIX: str = ".md"
_TABLE_LINK_STOPS: frozenset[str] = frozenset("/)")
_HEADER_ARROWS: frozenset[str] = frozenset("↓↑")


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def table_link_stems(text: str) -> list[str]:
    """File stems of the ``tables/<stem>.md`` links in an Evidence Index, in order.

    A link such as ``[tables/table3_lbcs_sizes.md](tables/table3_lbcs_sizes.md)``
    yields ``table3_lbcs_sizes``, the ``table_id`` `load_evidence_tables`
    assigns. ``figures/*.md`` links in the same index are not matched (the
    ``tables/`` prefix disambiguates), so only declared tables are collected.
    ``tables/`` must not follow a word character, which keeps ``subtables/x.md``
    out while still allowing a nested ``.../tables/deep.md`` path (preceded by
    ``/``). The path after ``tables/`` runs to the next ``/``, ``)``, or
    whitespace, and the stem is the longest non-empty prefix of it that is
    followed by ``.md``.
    """

    stems: list[str] = []
    start = text.find(_TABLE_LINK_PREFIX)
    while start != -1:
        if start == 0 or not _is_word_char(text[start - 1]):
            path_start = start + len(_TABLE_LINK_PREFIX)
            path_end = path_start
            while (
                path_end < len(text)
                and text[path_end] not in _TABLE_LINK_STOPS
                and not text[path_end].isspace()
            ):
                path_end += 1
            path = text[path_start:path_end]
            suffix = path.rfind(_TABLE_LINK_SUFFIX, 1)
            if suffix != -1:
                stems.append(path[:suffix])
        start = text.find(_TABLE_LINK_PREFIX, start + 1)
    return stems


def match_meta_bullet(line: str) -> tuple[str, str] | None:
    """``(label, value)`` of a stripped ``- **Label**: value`` line, else ``None``.

    The label runs to the first ``*`` and must be closed by ``**``.
    """

    if not line.startswith("-"):
        return None
    after_dash = line[1:].lstrip()
    if len(after_dash) == len(line) - 1 or not after_dash.startswith("**"):
        return None
    label, star, rest = after_dash[2:].partition("*")
    if not label or not star or not rest.startswith("*"):
        return None
    rest = rest[1:].lstrip()
    if not rest.startswith(":"):
        return None
    return label, rest[1:].lstrip()


def match_heading(line: str) -> tuple[int, str] | None:
    """``(level, title)`` of a stripped ``#``-to-``######`` heading line, else ``None``."""

    level = len(line) - len(line.lstrip("#"))
    if not 1 <= level <= 6:
        return None
    title = line[level:].lstrip()
    if len(title) == len(line) - level:
        return None
    title = title.rstrip()
    return (level, title) if title else None


def is_ruler(line: str) -> bool:
    """A stripped line of three or more ``-`` and nothing else."""

    return len(line) >= 3 and line == "-" * len(line)


def is_separator_cell(cell: str) -> bool:
    """An optional ``:``, three or more ``-``, then an optional ``:``."""

    dashes = cell.removeprefix(":").removesuffix(":")
    return len(dashes) >= 3 and dashes == "-" * len(dashes)


def strip_header_arrow(header: str) -> str:
    """Drop one trailing direction arrow and the whitespace around it.

    Only the last arrow goes: ``acc ↑↓`` keeps ``acc ↑``. A header without a
    trailing arrow is returned unchanged.
    """

    trimmed = header.rstrip()
    if trimmed and trimmed[-1] in _HEADER_ARROWS:
        return trimmed[:-1].rstrip()
    return header


def _split_unescaped_pipes(text: str) -> list[str]:
    """Split ``text`` on every ``|`` that does not directly follow a backslash."""

    parts: list[str] = []
    start = 0
    for index, ch in enumerate(text):
        if ch == "|" and (index == 0 or text[index - 1] != "\\"):
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return parts


def split_table_row(line: str) -> list[str]:
    """Split one ``| a | b |`` markdown row into stripped cell strings.

    Splits on unescaped pipes only; ``\\|`` unescapes to a literal ``|``
    inside a cell. A trailing pipe is tolerated (and expected). ``line``
    must begin with ``|`` after surrounding whitespace is stripped.
    """

    s = line.strip()
    parts = _split_unescaped_pipes(s[1:])  # caller guarantees a leading "|"
    if parts and not parts[-1].strip():
        parts = parts[:-1]
    return [p.strip().replace("\\|", "|") for p in parts]
