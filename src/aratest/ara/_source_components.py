"""Bounded, opt-in source components; the ordinary cell grammar is unchanged."""

from __future__ import annotations

from aratest._evidence_cells import (
    _is_num,
    _normalize_numeric_text,
    parse_cell,
    strip_emphasis,
)
from aratest._evidence_markdown import split_table_row, strip_header_arrow
from aratest.ara.evidence_map import NumericAxisSource, ProjectionSource
from aratest.evidence import Cell, CellPosition, Coordinate


def has_approximation_marker(quote: str) -> bool:
    if "≈" in quote or "~" in quote:
        return True
    words = "".join(
        character if character.isalpha() else " " for character in quote.lower()
    ).split()
    return any(word in {"approximate", "approximately", "approximation"} for word in words)


def _scalar_token(raw: str) -> Cell:
    token = strip_emphasis(raw.strip())
    if token.startswith(("≈", "~")):
        token = token[1:].strip()
    if any(marker in token for marker in ("↑", "↓", "⇑", "⇓")):
        raise ValueError("a projected component must be one complete numeric token")
    normalized = _normalize_numeric_text(token.replace("\N{MINUS SIGN}", "-"))
    if not _is_num(normalized):
        raise ValueError(f"not a complete numeric token: {raw!r}")
    return parse_cell(raw)


def _inline_code_scalar(raw: str) -> Cell:
    token = strip_emphasis(raw.strip())
    approximate = ""
    if token.startswith(("≈", "~")):
        approximate, token = token[0], token[1:].strip()
    width = len(token) - len(token.lstrip("`"))
    if not width or len(token) <= 2 * width or not token.endswith("`" * width):
        raise ValueError("expected one complete balanced inline-code scalar")
    inner = token[width:-width].strip()
    if "`" in inner or "*" in inner:
        raise ValueError("inline-code content must be one literal scalar")
    return _scalar_token(approximate + inner)


def source_component(
    source: ProjectionSource,
    coordinate: Coordinate,
    cell: Cell,
    position: CellPosition,
    lines: list[str],
    key_count: int,
) -> tuple[Cell, str, CellPosition]:
    """Return parsed token, untouched raw source field and its physical position."""
    if isinstance(source, NumericAxisSource):
        parsed = dict(coordinate)
        if source.axis not in parsed or source.column >= key_count:
            raise ValueError("numeric_axis must name an actual parsed key column")
        header_index = position.line - 1
        while header_index > 0 and lines[header_index - 1].strip().startswith("|"):
            header_index -= 1
        headers = split_table_row(lines[header_index])
        if strip_header_arrow(headers[source.column]).strip() != source.axis:
            raise ValueError("numeric_axis column does not have the declared axis header")
        raw = split_table_row(lines[position.line - 1])[source.column]
        if strip_emphasis(raw) != parsed[source.axis]:
            raise ValueError("numeric_axis source field does not match its parsed coordinate")
        return _scalar_token(raw), raw, CellPosition(position.line, source.column)

    raw = cell.raw
    token = strip_emphasis(raw)
    if source.kind == "inline_code_scalar":
        return _inline_code_scalar(raw), raw, position

    if source.kind == "parenthetical_percentage":
        primary, separator, secondary = token.partition("(")
        if (
            not separator
            or not secondary.endswith(")")
            or "(" in secondary
            or ")" in secondary[:-1]
        ):
            raise ValueError("expected one primary scalar and one parenthetical percentage")
        primary_cell = _scalar_token(primary.strip())
        token = secondary[:-1].strip()
        if not token.endswith("%"):
            raise ValueError("parenthetical component must explicitly be a percentage")
        secondary_cell = _scalar_token(token)
        if primary_cell.approximate and not secondary_cell.approximate:
            secondary_cell = Cell(
                raw=secondary_cell.raw,
                value=secondary_cell.value,
                std=None,
                approximate=True,
                count=None,
            )
        return secondary_cell, raw, position

    approximate = ""
    if token.startswith(("≈", "~")):
        approximate, token = token[0], token[1:].strip()
    token = token.removeprefix("up to ")
    if token.endswith(" higher"):
        token = token.removesuffix(" higher")
        if not token.endswith("\N{MULTIPLICATION SIGN}"):
            raise ValueError("the 'higher' suffix requires an explicit multiplier")
    token = token.removesuffix("\N{MULTIPLICATION SIGN}").strip()
    return _scalar_token(approximate + token), raw, position
