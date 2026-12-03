"""Cell-level parsing for ARA evidence tables.

Handles the cell "format zoo" observed in compiled ARA evidence tables:

- plain decimals (``0.903``), integers, scientific notation;
- mean±std (``76.9±2.5``, with or without spaces around ``±``);
- ``≈``- or ``~``-prefixed approximate readings (``≈957``, ``~0.05``),
  retaining the approximate flag alongside the numeric value;
- N/M count fractions (``12 / 40``, ``4/11``) — NOT derived into a
  comparable ``value`` in v1, only recorded as ``count``;
- header-declared best/average pairs (``24.8 / 20.0``), recorded as named
  non-comparable values when the table parser supplies the format hint;
- em-dash / en-dash (U+2013) / hyphen / blank missing-value markers;
- bold emphasis wrapping (``**79.7**``, ``**89.98 (68.53%)**``) — emphasis is
  stripped before parsing; the original text survives in ``Cell.raw``;
- trailing footnote asterisk (``1935*``) — the marker is stripped from the
  parsed value and survives only in ``Cell.raw``;
- parenthetical secondary metrics (``89.98 (68.53%)``) — the primary number
  becomes ``value``; the parenthetical is deliberately NOT modeled as an
  axis and survives only in ``Cell.raw``. If it says that the number is
  approximate (``957 (approx.)``), the cell is approximate;
- percent signs (``93.2%``) — the number parses (93.2) and is not divided by
  100; `prints_percent` says whether the sign was there;
- thousands separators (``32,185``) — inter-digit commas are stripped before
  matching; the value parses (32185.0). ``0,123`` is not such a number and stays
  a label;
- relative-delta annotations (``63.4`` followed by an up/down arrow and a
  number) — the trailing arrow+number is presentation (like the header arrows
  the table parser strips) and is removed; the leading value parses (63.4);
- Unicode minus (U+2212) — normalized to ASCII ``-`` before matching.

Soft-relax policy (was reject-loudly): a cell that contains an ASCII digit but
matches none of the known formats is treated as a **non-comparable label**
(``value=None``) and a warning is logged — not raised. Whole tables are no
longer dropped for one digit-bearing descriptive cell (e.g. an input-shape
column like ``224 x 224 x 3`` or a ``Mao et al. (2023)`` citation column). A ``None`` cell
is never asserted on, so this preserves soundness (the auditor degrades toward
inconclusive, never toward a false ``holds``); the only cost is recall if a
genuine metric is mis-classified as a label, which also degrades to
inconclusive. A cell with no ASCII digit at all is a non-numeric label as
before. Note: a cell that *matches* a numeric format but overflows to a
non-finite float still raises — that invariant (no non-finite ``Cell.value``)
is unchanged.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from ._id_shape import decimal_run_end

logger: logging.Logger = logging.getLogger(__name__)

EvidenceCellFormat = Literal["standard", "best_average"]

type ApproximateMarker = Literal["≈", "~"]
"""A leading character that marks a cell's number as approximate."""

APPROXIMATE_MARKERS: Final[tuple[ApproximateMarker, ...]] = ("≈", "~")
"""The approximate markers recognized by all evidence readers by default."""
_APPROXIMATE_WORDS: Final[frozenset[str]] = frozenset(
    {
        "about",
        "approx",
        "approximate",
        "approximately",
        "approximation",
        "around",
        "ca",
        "circa",
        "est",
        "estimate",
        "estimated",
        "roughly",
    }
)
"""Words in a parenthetical that say the number before it is approximate."""

_EVIDENCE_CELL_FORMATS: frozenset[EvidenceCellFormat] = frozenset({"standard", "best_average"})

# The numeric grammar. "Digit" means any character `str.isdecimal` accepts,
# so Unicode decimal digits count; `float()` and `int()` read them too.
#
#   FLOAT := [+-]? (DIGITS ("." DIGITS)? | "." DIGITS) ([eE] [+-]? DIGITS)?
#   NUM   := FLOAT "%"?            (the percent unit is dropped)
#
# Formats, each spanning the whole normalized cell (WS is any `str.isspace`
# run, possibly empty):
#
#   best/average  FLOAT WS "/" WS FLOAT
#   count         DIGITS WS "/" WS DIGITS
#   mean ± std    NUM WS "±" WS NUM
#   paren         NUM WS "(" text without parentheses ")"
#   plain         NUM
#
# `float()` alone would also accept `nan`, `inf`, `1_000`, and surrounding
# whitespace, so a token is checked against this grammar before it is read.
# Every token is matched as long as the grammar allows. A shorter match would
# leave a digit, `.`, `e`, `E`, or `%` next, and no format continues with one
# of those, so the longest match is the only one that can complete a format.
_SIGNS: frozenset[str] = frozenset("+-")
_EXPONENT_MARKS: frozenset[str] = frozenset("eE")
_DELTA_ARROWS: tuple[str, ...] = ("↑", "↓", "⇑", "⇓")

type _TokenEnd = Callable[[str, int], int | None]

# Tokens that denote a missing / not-applicable cell: empty, em-dash,
# en-dash, lone ASCII hyphen.
_MISSING_TOKENS: frozenset[str] = frozenset({"", "—", "–", "-"})  # noqa: RUF001
_ASCII_DIGITS: frozenset[str] = frozenset("0123456789")

_UNICODE_MINUS: str = "−"  # noqa: RUF001


def _digits_end(s: str, start: int) -> int | None:
    """End of the DIGITS token at `start`, or `None` when there is none."""

    end = decimal_run_end(s, start)
    return end if end > start else None


def _float_end(s: str, start: int) -> int | None:
    """End of the longest FLOAT token at `start`, or `None` when there is none."""

    index = start + 1 if s.startswith(("+", "-"), start) else start
    integer_end = decimal_run_end(s, index)
    if integer_end > index:
        index = integer_end
        if s.startswith(".", index) and (fraction_end := _digits_end(s, index + 1)):
            index = fraction_end
    elif s.startswith(".", index) and (fraction_end := _digits_end(s, index + 1)):
        index = fraction_end
    else:
        return None
    if index < len(s) and s[index] in _EXPONENT_MARKS:
        exponent_start = index + 1
        if exponent_start < len(s) and s[exponent_start] in _SIGNS:
            exponent_start += 1
        if exponent_end := _digits_end(s, exponent_start):
            index = exponent_end
    return index


def _num_end(s: str, start: int) -> int | None:
    """End of the longest NUM token (FLOAT with an optional `%`) at `start`."""

    end = _float_end(s, start)
    if end is not None and s.startswith("%", end):
        return end + 1
    return end


def _skip_space(s: str, start: int) -> int:
    index = start
    while index < len(s) and s[index].isspace():
        index += 1
    return index


def _is_num(s: str) -> bool:
    """Whether all of `s` is one NUM token."""

    return _num_end(s, 0) == len(s)


def _split_pair(s: str, token_end: _TokenEnd, separator: str) -> tuple[str, str] | None:
    """The two tokens of `TOKEN WS separator WS TOKEN` spanning all of `s`."""

    first_end = token_end(s, 0)
    if first_end is None:
        return None
    index = _skip_space(s, first_end)
    if not s.startswith(separator, index):
        return None
    second_start = _skip_space(s, index + len(separator))
    if token_end(s, second_start) != len(s):
        return None
    return s[:first_end], s[second_start:]


def _paren_parts(s: str) -> tuple[str, str] | None:
    """The NUM and the text of `NUM WS "(" text without parentheses ")"` spanning all of `s`."""

    end = _num_end(s, 0)
    if end is None:
        return None
    open_index = _skip_space(s, end)
    if not s.startswith("(", open_index) or not s.endswith(")"):
        return None
    inner = s[open_index + 1 : -1]
    if "(" in inner or ")" in inner:
        return None
    return s[:end], inner


def _says_approximate(text: str) -> bool:
    words = "".join(character if character.isalpha() else " " for character in text.lower())
    return not _APPROXIMATE_WORDS.isdisjoint(words.split())


def _is_thousands_comma(s: str, index: int) -> bool:
    """A comma after a digit and before exactly one group of three digits.

    A comma that groups exactly three trailing digits is a thousands separator
    (32,185 / 1,234,567); ML tables never use comma as a decimal point. The
    group must be a full three digits followed by a non-digit or the end, so
    single-digit-group comma cells — unspaced list cells like "1,2,3" or "0,1",
    and mis-groupings like "3,50" — do NOT qualify and fall through to the label
    path (value=None, never a fabricated comparable number). Comma-space list
    cells ("0, 100, 145") likewise stay labels. Neighbours are read from the
    original text, so in "1,234,567" both commas qualify. The group before the
    first comma has one to three digits and does not start with a zero, so
    "0,123" and "1234,567" stay labels as well.
    """

    if decimal_run_end(s, index + 1) != index + 4:
        return False
    start = index
    while start > 0 and s[start - 1].isdecimal():
        start -= 1
    if index - start == 3 and start > 0 and s[start - 1] == ",":
        return _is_thousands_comma(s, start - 1)
    return 1 <= index - start <= 3 and int(s[start]) != 0


def _strip_delta_suffix(s: str) -> str:
    """Remove a trailing relative-change annotation such as ``63.4 ↑2.3``.

    The annotation is an up/down arrow, an optional sign, DIGITS with an
    optional "." DIGITS fraction, an optional `%`, then only whitespace. The
    arrow is presentation; the leading value is the metric. Whitespace before
    the arrow goes with it.
    """

    arrow = max(s.rfind(mark) for mark in _DELTA_ARROWS)
    if arrow == -1:
        return s
    tail = s[arrow + 1 :].rstrip()
    index = 1 if tail.startswith(("+", "-")) else 0
    integer_end = _digits_end(tail, index)
    if integer_end is None:
        return s
    index = integer_end
    if tail.startswith(".", index):
        fraction_end = _digits_end(tail, index + 1)
        if fraction_end is None:
            return s
        index = fraction_end
    if tail.startswith("%", index):
        index += 1
    return s[:arrow].rstrip() if index == len(tail) else s


def _normalize_numeric_text(s: str) -> str:
    """Apply lossless numeric normalizations before format matching.

    Strips thousands-separator commas and a trailing relative-delta arrow
    annotation. Unicode minus is normalized earlier (before the missing-token
    check). Never touches `Cell.raw` — only the string the matchers see.
    """

    s = "".join(ch for index, ch in enumerate(s) if ch != "," or not _is_thousands_comma(s, index))
    return _strip_delta_suffix(s).strip()


@dataclass(frozen=True)
class BestAverageValue:
    """Named components from one header-declared best/average cell."""

    best: float
    average: float

    def __post_init__(self) -> None:
        """Reject direct construction with non-finite components."""

        if not math.isfinite(self.best) or not math.isfinite(self.average):
            raise ValueError("best_average components must be finite")


@dataclass(frozen=True)
class Cell:
    """One parsed table cell.

    ``raw`` always preserves the original cell text (outer whitespace
    trimmed) including emphasis markers, footnote asterisks, and
    parenthetical secondaries that the numeric fields drop.
    """

    raw: str
    value: float | None
    std: float | None
    approximate: bool
    count: tuple[int, int] | None
    best_average: BestAverageValue | None = None

    def __post_init__(self) -> None:
        """Keep named best/average pairs separate from scalar representations."""

        if self.best_average is not None and (
            self.value is not None or self.std is not None or self.count is not None
        ):
            raise ValueError("best_average cells cannot also carry value, std, or count")


def strip_emphasis(text: str) -> str:
    """Strip one layer of surrounding markdown emphasis (``**x**`` or ``*x*``)."""

    for marker in ("**", "*"):
        width = len(marker)
        if text.startswith(marker) and text.endswith(marker) and len(text) > 2 * width:
            return text[width:-width].strip()
    return text


def _parse_num(token: str) -> float:
    """Parse a NUM token, dropping a trailing percent sign.

    Raises `ValueError` when the token overflows to a non-finite float
    (e.g. ``1e400`` → inf): no code path may produce a `Cell` with a
    non-finite ``value`` or ``std``.
    """

    value = float(token.removesuffix("%"))
    if not math.isfinite(value):
        raise ValueError(f"cell value overflows to non-finite {value}: {token!r}")
    return value


def _strip_approximate_marker(
    s: str, approximate_markers: tuple[ApproximateMarker, ...]
) -> tuple[str, bool]:
    """Remove one leading approximate marker from `approximate_markers`, if present."""

    if s.startswith(approximate_markers):
        return s[1:].strip(), True
    return s, False


def parse_cell(
    raw: str,
    *,
    cell_format: EvidenceCellFormat = "standard",
    approximate_markers: tuple[ApproximateMarker, ...] = APPROXIMATE_MARKERS,
) -> Cell:
    """Parse a single table-cell string into a `Cell`.

    ``best_average`` format requires exactly two finite numeric components
    separated by ``/`` and records them without manufacturing a comparable
    scalar value. The default ``standard`` format retains the existing count
    fraction and scalar behavior.

    Raises `ValueError` for numeric values that overflow to non-finite floats.
    Unrecognized cells are non-comparable labels with ``value=None``;
    digit-bearing labels also produce a warning.

    ``approximate_markers`` lists the leading characters that mark the
    number as approximate; the default recognizes both ``≈`` and ``~``.
    """

    if cell_format not in _EVIDENCE_CELL_FORMATS:
        raise ValueError(f"unsupported evidence cell format: {cell_format!r}")

    original = raw.strip()
    s = strip_emphasis(original).replace(_UNICODE_MINUS, "-")

    if s in _MISSING_TOKENS:
        return Cell(raw=original, value=None, std=None, approximate=False, count=None)

    s = _normalize_numeric_text(s)
    s, approximate = _strip_approximate_marker(s, approximate_markers)

    if cell_format == "best_average":
        if pair := _split_pair(s, _float_end, "/"):
            best, average = pair
            return Cell(
                raw=original,
                value=None,
                std=None,
                approximate=approximate,
                count=None,
                best_average=BestAverageValue(
                    best=_parse_num(best),
                    average=_parse_num(average),
                ),
            )
        return _label_or_reject(original, raw, s, approximate=approximate)

    # Footnote marker: a single trailing asterisk after a value (`1935*`).
    if s.endswith("*") and not s.endswith("**"):
        s = s[:-1].rstrip()

    if count := _split_pair(s, _digits_end, "/"):
        numerator, denominator = count
        return Cell(
            raw=original,
            value=None,
            std=None,
            approximate=approximate,
            count=(int(numerator), int(denominator)),
        )

    if spread := _split_pair(s, _num_end, "±"):
        mean, std = spread
        return Cell(
            raw=original,
            value=_parse_num(mean),
            std=_parse_num(std),
            approximate=approximate,
            count=None,
        )

    if (parts := _paren_parts(s)) is not None:
        primary, remark = parts
        return Cell(
            raw=original,
            value=_parse_num(primary),
            std=None,
            approximate=approximate or _says_approximate(remark),
            count=None,
        )

    if _is_num(s):
        return Cell(
            raw=original,
            value=_parse_num(s),
            std=None,
            approximate=approximate,
            count=None,
        )

    return _label_or_reject(original, raw, s, approximate=approximate)


def _value_token(s: str) -> str | None:
    """The numeric token `parse_cell` reads as the cell's scalar ``value``.

    Deliberately mirrors `parse_cell`'s format ladder rather than refactoring
    it: the two branch on the same formats in the same order, but `parse_cell`
    builds a different `Cell` shape per branch while this returns only the
    token. The duplication is held honest by
    `tests/test_evidence_cell_precision.py`, which asserts over the whole
    vendored corpus and the fixture zoo that a token exists exactly when
    ``Cell.value`` is not ``None`` and always parses back to it.

    Returns ``None`` for count fractions (no comparable scalar is derived in
    v1) and for anything that matches no numeric format.
    """

    if _split_pair(s, _digits_end, "/"):
        return None
    if spread := _split_pair(s, _num_end, "±"):
        return spread[0]
    if (parts := _paren_parts(s)) is not None:
        return parts[0]
    if _is_num(s):
        return s
    return None


def _printed_text(raw: str, approximate_markers: tuple[ApproximateMarker, ...]) -> str:
    """A raw cell after the same normalizations as `parse_cell`; empty for a missing value."""

    s = strip_emphasis(raw.strip()).replace(_UNICODE_MINUS, "-")
    if s in _MISSING_TOKENS:
        return ""
    s = _normalize_numeric_text(s)
    s, _ = _strip_approximate_marker(s, approximate_markers)
    if s.endswith("*") and not s.endswith("**"):
        s = s[:-1].rstrip()
    return s


def prints_percent(raw: str) -> bool:
    """Whether the number that `parse_cell` reads from this cell has a percent sign.

    In ``93.2 ± 0.5%`` one sign stands for both numbers.
    """

    text = _printed_text(raw, APPROXIMATE_MARKERS)
    if spread := _split_pair(text, _num_end, "±"):
        return any(token.endswith("%") for token in spread)
    token = _value_token(text)
    return token is not None and token.endswith("%")


def displayed_decimals(
    raw: str,
    *,
    cell_format: EvidenceCellFormat = "standard",
    approximate_markers: tuple[ApproximateMarker, ...] = APPROXIMATE_MARKERS,
) -> int | None:
    """Decimal places the cell's value is *printed* to, or ``None``.

    The lexical resolution of one cell, recovered from its original text — the
    input to the precision-derived margin policy. ``None`` means
    the cell carries no comparable scalar (missing, label, count fraction, or
    a ``best_average`` pair), and therefore has no displayed quantum.

    The count is of the *displayed quantum*, not of mantissa digits, so
    scientific notation is folded: ``1.2e-3`` prints to a quantum of ``1e-4``
    and yields ``4``, and ``1e5`` yields ``-5`` (a quantum of 100000). Percent
    signs, footnote asterisks, emphasis, thousands separators, unicode minus,
    approximation markers and trailing delta arrows are all normalized away
    first, exactly as `parse_cell` normalizes them, so the recovered precision
    describes the same token `parse_cell` turned into ``Cell.value``. Pass the
    same ``approximate_markers`` given to `parse_cell`.
    """

    if cell_format not in _EVIDENCE_CELL_FORMATS:
        raise ValueError(f"unsupported evidence cell format: {cell_format!r}")
    if cell_format == "best_average":
        return None  # a named pair, never a comparable scalar

    token = _value_token(_printed_text(raw, approximate_markers))
    if token is None:
        return None

    body = token.removesuffix("%")
    lowered = body.lower()
    if "e" in lowered:
        split = lowered.index("e")
        mantissa, exponent = body[:split], body[split + 1 :]
    else:
        mantissa, exponent = body, ""
    _, _, fraction = mantissa.partition(".")
    return len(fraction) - (int(exponent) if exponent else 0)


def _label_or_reject(original: str, raw: str, s: str, *, approximate: bool) -> Cell:
    """Return a non-comparable label cell for a digit-bearing non-format cell.

    Soft-relax policy (see module docstring): a cell that carries an ASCII
    digit but matched no known numeric format is a descriptive label, not a
    hard error — the whole table used to be dropped for such a cell. Warn and
    record it as ``value=None`` so the table survives and the cell is simply
    not comparable. A cell with no digit at all is a plain label (no warning).
    """

    if any(c in _ASCII_DIGITS for c in s):
        logger.warning(
            "evidence cell has digits but matches no known format; "
            "treating as non-comparable label: %r",
            raw,
        )
    return Cell(raw=original, value=None, std=None, approximate=approximate, count=None)
