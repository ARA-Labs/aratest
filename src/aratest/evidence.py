"""Parse ARA ``evidence/tables/*.md`` files into axis-coordinate `EvidenceTable`s.

An evidence table file looks like:

    # Table 2: <title>
    - **Source**: Table 2, Section 4.1
    - **Caption**: "..."
    - **Conditions**: ...

    ## <optional section heading, e.g. a dataset name>

    | key col(s) | data col | data col |
    |---|---|---|
    | ... | 76.9±2.5 | — |

    **Notes**: trailing prose

Axis model
----------

Every cell is addressed by a `Coordinate`: a sorted tuple of
``(axis_name, axis_value)`` string pairs. Axes are inferred as follows
(all deterministic, all documented against the real corpus):

- **Key columns**: the shortest leading run of columns whose row-value
  tuples are unique across the sub-table's body rows. Each key column
  becomes an axis named by its (arrow-stripped) header text, valued by the
  row's cell text verbatim (emphasis stripped). This handles both
  single-column keys (``Model``, ``k``) and split multi-column keys
  (``Element`` + ``OOD``, ``LLaVA using`` + ``ε``).
- **Data columns, paired by header naming convention**: when every data
  header splits at its last space into ``prefix + suffix`` and every prefix
  carries the identical suffix set (≥2 prefixes, ≥2 suffixes, e.g.
  ``ImgN-R R²`` / ``ImgN-R PEA``), the column axis decomposes into two
  axes: ``group`` (the prefix) and ``measure`` (the suffix). The pairing
  requires at least 2 prefixes and at least 2 suffixes.
- **Data columns, otherwise**: a single axis named ``column``, valued by
  the header text.
- **Section headings**: a ``##``-level markdown heading preceding a table
  becomes a ``section`` axis on all of that table's cells (this is how the
  lbcs tables express their dataset axis).

Header direction arrows (``↓`` / ``↑``) are stripped from the *end* of
header text before it is used as an axis value; the arrow is presentation,
not identity. Superscripts and other unicode (``R²``, ``ε``) are kept
verbatim.

Non-table content that is not recognized metadata (trailing ``**Notes**``
prose, footnote bullets, unknown bolded bullets) is recorded opaquely in
``residual_note``, never parsed into cells. Thematic-break lines (``---``)
and the ``#``-level document title are skipped.

Reject-loudly policy: malformed separator rows, ragged rows, duplicate
column headers, duplicate cell coordinates, axis-name collisions,
inconsistent axes across sub-tables, files without any table, and
digit-bearing unparseable cells all raise ``ValueError`` naming the
table_id and (where applicable) the 1-based line number.

Determinism: ``cells`` is built by inserting entries in sorted coordinate
order (Python dicts preserve insertion order), so iteration order is a pure
function of the parsed bytes. `load_evidence_tables` globs in sorted order.

Selection policy seam: `load_evidence_tables` stays deliberately unfiltered
— every parseable table on disk is returned, because the offline ``audit``
path must see them all. This module also hosts the shared Evidence Index
*restriction* policy, `select_evidence_tables`: restriction is a caller's choice, and this module
is where that choice is implemented once so callers can never drift apart.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ._evidence_cells import (
    APPROXIMATE_MARKERS,
    ApproximateMarker,
    BestAverageValue,
    Cell,
    EvidenceCellFormat,
    displayed_decimals,
    parse_cell,
    strip_emphasis,
)
from ._evidence_layout import EvidenceLayout, StackedHeaderLayout
from ._evidence_markdown import (
    is_ruler,
    is_separator_cell,
    match_heading,
    match_meta_bullet,
    split_table_row,
    strip_header_arrow,
    table_link_stems,
)

__all__ = [
    "COLUMN_AXIS",
    "GROUP_AXIS",
    "MEASURE_AXIS",
    "SECTION_AXIS",
    "BestAverageValue",
    "Cell",
    "CellPosition",
    "Coordinate",
    "EvidenceBlock",
    "EvidenceCellFormat",
    "EvidenceSelection",
    "EvidenceTable",
    "EvidenceTableParseError",
    "IndexUnavailableReason",
    "displayed_decimals",
    "index_table_links",
    "load_evidence_tables",
    "parse_cell",
    "parse_table_blocks",
    "parse_table_md",
    "read_evidence_index",
    "select_evidence_tables",
    "split_table_row",
    "table_cell_positions",
]


logger = logging.getLogger(__name__)

# A cell coordinate: hashable, sorted tuple of (axis, value) pairs.
Coordinate = tuple[tuple[str, str], ...]

SECTION_AXIS: str = "section"
COLUMN_AXIS: str = "column"
GROUP_AXIS: str = "group"
MEASURE_AXIS: str = "measure"

_METADATA_ALIASES: dict[str, str] = {
    "source": "source",
    "caption": "caption",
    "conditions": "conditions",
    "experimental conditions": "conditions",
}

_BEST_AVERAGE_HEADER_SUFFIX: str = "Best / Average"


@dataclass(frozen=True)
class EvidenceTable:
    """One parsed evidence-table file, addressed by axis coordinates."""

    table_id: str
    source: str
    caption: str
    conditions: str | None
    axes: tuple[str, ...]
    cells: dict[Coordinate, Cell]
    residual_note: str | None


@dataclass(frozen=True, slots=True)
class CellPosition:
    """Where one parsed cell sits in its source text.

    ``line`` is the 1-based line of the cell's data row. ``column`` is the
    0-based index of the cell among that row's cells as `split_table_row`
    returns them, key columns included.
    """

    line: int
    column: int


type EvidenceTableParseReason = Literal[
    "duplicate_coordinate",
    "invalid_number",
    "invalid_structure",
    "ragged_row",
]
"""Why a table failed to parse.

`parse_table_md` reports a numeric cell that overflows to a non-finite float
as ``invalid_structure``; only `parse_table_blocks` uses ``invalid_number``.
"""


@dataclass(frozen=True)
class EvidenceBlock:
    """The cells of one evidence file that share one axis set.

    A file whose sub-tables have different axes parses into one block per
    distinct axis set. ``cells`` and ``positions`` have the same keys, in
    sorted coordinate order.
    """

    axes: tuple[str, ...]
    cells: dict[Coordinate, Cell]
    positions: dict[Coordinate, CellPosition]


class EvidenceTableParseError(ValueError):
    """Structural Markdown-table failure with accounting-stable classification."""

    def __init__(self, reason: EvidenceTableParseReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _infer_key_count(table_id: str, line_no: int, body: list[list[str]], ncols: int) -> int:
    """Return the shortest leading column count whose row tuples are unique."""

    for k in range(1, ncols):
        keys = [tuple(row[:k]) for row in body]
        if len(set(keys)) == len(keys):
            return k
    raise EvidenceTableParseError(
        "invalid_structure",
        (
            f"{table_id}: line {line_no}: cannot infer key columns — "
            "no leading column prefix uniquely identifies rows"
        ),
    )


def _try_pair_split(headers: list[str]) -> list[tuple[tuple[str, str], ...]] | None:
    """Detect prefix-paired data headers (``ImgN-R R²`` / ``ImgN-R PEA``).

    Returns per-column axis pairs ``((GROUP_AXIS, prefix), (MEASURE_AXIS,
    suffix))`` when every header splits at its last space and every prefix
    carries the identical suffix set (≥2 prefixes, ≥2 suffixes); otherwise
    ``None``.
    """

    split: list[tuple[str, str]] = []
    for h in headers:
        idx = h.rfind(" ")
        if idx <= 0:
            return None
        split.append((h[:idx].strip(), h[idx + 1 :].strip()))
    prefixes = {p for p, _ in split}
    suffixes = {s for _, s in split}
    if len(prefixes) < 2 or len(suffixes) < 2 or len(split) != len(set(split)):
        return None
    by_prefix: dict[str, set[str]] = {}
    for p, s in split:
        by_prefix.setdefault(p, set()).add(s)
    if any(seen != suffixes for seen in by_prefix.values()):
        return None
    return [((GROUP_AXIS, p), (MEASURE_AXIS, s)) for p, s in split]


def _cell_format_for_header(header: str) -> EvidenceCellFormat:
    """Classify a complete data header after removing a direction arrow."""

    normalized = strip_header_arrow(header).strip()
    if normalized.endswith(_BEST_AVERAGE_HEADER_SUFFIX):
        return "best_average"
    return "standard"


def _stacked_column_pairs(
    table_id: str,
    line_no: int,
    headers: list[str],
    body: list[tuple[int, list[str]]],
    layout: StackedHeaderLayout,
) -> list[Coordinate]:
    """Read complete column coordinates from the original consecutive header rows."""

    if len(body) <= len(layout.rows):
        raise EvidenceTableParseError(
            "invalid_structure",
            f"{table_id}: line {line_no}: stacked headers require every declared row and a data row",
        )
    header_values = [(layout.header_axis, headers[1:])]
    for declared, (row_line, cells_raw) in zip(layout.rows, body, strict=False):
        if cells_raw[0] != declared.row_label:
            raise EvidenceTableParseError(
                "invalid_structure",
                f"{table_id}: line {row_line}: expected stacked header row {declared.row_label!r}",
            )
        header_values.append((declared.axis, cells_raw[1:]))
    pairs: list[Coordinate] = []
    for column in range(len(headers) - 1):
        coordinate = tuple(
            sorted((axis, strip_emphasis(values[column])) for axis, values in header_values)
        )
        if any(not value for _, value in coordinate):
            raise EvidenceTableParseError(
                "invalid_structure",
                f"{table_id}: line {line_no}: stacked header column {column + 1} has a missing value",
            )
        pairs.append(coordinate)
    if len(set(pairs)) != len(pairs):
        raise EvidenceTableParseError(
            "invalid_structure",
            f"{table_id}: line {line_no}: stacked header columns have duplicate full coordinates",
        )
    reserved = {layout.header_label, *(row.row_label for row in layout.rows)}
    for row_line, cells_raw in body[len(layout.rows) :]:
        label = strip_emphasis(cells_raw[0])
        if not label or label in reserved:
            raise EvidenceTableParseError(
                "invalid_structure",
                f"{table_id}: line {row_line}: missing or ambiguous stacked data row label",
            )
    return pairs


def _parse_block(
    table_id: str,
    block: list[tuple[int, str]],
    section: str | None,
    *,
    approximate_markers: tuple[ApproximateMarker, ...],
    cell_error_reason: EvidenceTableParseReason,
    stacked_headers: StackedHeaderLayout | None = None,
) -> tuple[tuple[str, ...], list[tuple[Coordinate, Cell, CellPosition]]]:
    """Parse one contiguous ``|``-row block into (axis names, coord/cell/position triples).

    A cell `parse_cell` rejects (a number that overflows to a non-finite
    float) raises with ``cell_error_reason``.
    """

    first_line_no = block[0][0]
    if len(block) < 3:
        raise EvidenceTableParseError(
            "invalid_structure",
            (
                f"{table_id}: line {first_line_no}: table block needs a header row, "
                "a separator row, and at least one data row"
            ),
        )
    (_, header_line), (sep_line_no, sep_line) = block[0], block[1]
    raw_headers = split_table_row(header_line)
    headers = [strip_header_arrow(h).strip() for h in raw_headers]
    separator = split_table_row(sep_line)
    if len(separator) != len(headers) or not all(is_separator_cell(c) for c in separator):
        raise EvidenceTableParseError(
            "invalid_structure",
            (
                f"{table_id}: line {sep_line_no}: expected a `|---|`-style separator row "
                f"matching the header, got {sep_line!r}"
            ),
        )
    ncols = len(headers)
    if ncols < 2:
        raise EvidenceTableParseError(
            "invalid_structure",
            f"{table_id}: line {first_line_no}: table needs at least two columns",
        )

    body: list[tuple[int, list[str]]] = []
    for line_no, line in block[2:]:
        cells_raw = split_table_row(line)
        if len(cells_raw) != ncols:
            raise EvidenceTableParseError(
                "ragged_row",
                (
                    f"{table_id}: line {line_no}: row has {len(cells_raw)} cells, "
                    f"expected {ncols}: {line!r}"
                ),
            )
        body.append((line_no, cells_raw))

    if stacked_headers is not None:
        col_pairs = _stacked_column_pairs(
            table_id, first_line_no, raw_headers, body, stacked_headers
        )
        key_count = 1
        key_headers = [stacked_headers.row_axis]
        data_headers = raw_headers[1:]
        body = body[len(stacked_headers.rows) :]
    else:
        key_count = _infer_key_count(table_id, first_line_no, [row for _, row in body], ncols)
        key_headers = headers[:key_count]
        data_headers = headers[key_count:]
        if len(set(data_headers)) != len(data_headers):
            raise EvidenceTableParseError(
                "invalid_structure",
                f"{table_id}: line {first_line_no}: duplicate data column headers: {data_headers!r}",
            )

        paired_headers = _try_pair_split(data_headers)
        col_pairs = (
            paired_headers
            if paired_headers is not None
            else [((COLUMN_AXIS, h),) for h in data_headers]
        )

    axis_names: list[str] = list(key_headers)
    axis_names.extend(sorted({axis for pairs in col_pairs for axis, _ in pairs}))
    if section is not None:
        axis_names.append(SECTION_AXIS)
    if len(set(axis_names)) != len(axis_names):
        raise EvidenceTableParseError(
            "invalid_structure",
            f"{table_id}: line {first_line_no}: axis name collision among {axis_names!r}",
        )
    if any(not name for name in axis_names):
        raise EvidenceTableParseError(
            "invalid_structure",
            f"{table_id}: line {first_line_no}: empty axis name in {axis_names!r}",
        )

    entries: list[tuple[Coordinate, Cell, CellPosition]] = []
    for line_no, cells_raw in body:
        base: list[tuple[str, str]] = [
            (kh, strip_emphasis(kv)) for kh, kv in zip(key_headers, cells_raw, strict=False)
        ]
        if section is not None:
            base.append((SECTION_AXIS, section))
        for column, (data_header, pairs, cell_text) in enumerate(
            zip(data_headers, col_pairs, cells_raw[key_count:], strict=True),
            start=key_count,
        ):
            try:
                cell = parse_cell(
                    cell_text,
                    cell_format=(
                        "standard"
                        if stacked_headers is not None
                        else _cell_format_for_header(data_header)
                    ),
                    approximate_markers=approximate_markers,
                )
            except ValueError as exc:
                raise EvidenceTableParseError(
                    cell_error_reason,
                    f"{table_id}: line {line_no}: {exc}",
                ) from exc
            entries.append((tuple(sorted([*base, *pairs])), cell, CellPosition(line_no, column)))
    return tuple(sorted(axis_names)), entries


def parse_table_md(
    text: str, table_id: str, *, layout: EvidenceLayout | None = None
) -> EvidenceTable:
    """Parse one ``evidence/tables/*.md`` document into an `EvidenceTable`.

    Raises `ValueError` on any structural problem (see module docstring for
    the full reject-loudly list). ``table_id`` is used only for labeling the
    result and error messages; the directory loader passes the file stem.
    `layout` opts into declared stacked headers or exact standalone schema rows.
    """

    return _parse_table(text, table_id, layout=layout)[0]


def table_cell_positions(
    text: str, table_id: str, *, layout: EvidenceLayout | None = None
) -> dict[Coordinate, CellPosition]:
    """Map every coordinate `parse_table_md` yields to its `CellPosition` in ``text``.

    Accepts and rejects exactly the documents `parse_table_md` does, so the
    keys equal that table's ``cells`` keys.
    """

    return _parse_table(text, table_id, layout=layout)[1]


@dataclass(frozen=True)
class _ParsedEntries:
    """Every cell of one evidence file before the per-file checks, plus metadata."""

    blocks: list[tuple[tuple[str, ...], list[tuple[Coordinate, Cell, CellPosition]]]]
    metadata: dict[str, str]
    residual: list[str]


def _collect_entries(
    text: str,
    table_id: str,
    *,
    approximate_markers: tuple[ApproximateMarker, ...],
    cell_error_reason: EvidenceTableParseReason,
    layout: EvidenceLayout | None = None,
) -> _ParsedEntries:
    """Parse every table block of ``text``, in file order, without cross-block checks."""

    lines = text.splitlines()
    metadata: dict[str, str] = {}
    residual: list[str] = []
    blocks: list[tuple[tuple[str, ...], list[tuple[Coordinate, Cell, CellPosition]]]] = []
    section: str | None = None
    stacked = None if layout is None else layout.stacked_headers
    stacked_seen = False

    i = 0
    n = len(lines)
    while i < n:
        stripped = lines[i].strip()
        if stripped.startswith("|"):
            block: list[tuple[int, str]] = []
            while i < n and lines[i].strip().startswith("|"):
                block.append((i + 1, lines[i]))
                i += 1
            block_layout = None
            if layout is not None:
                raw_headers = split_table_row(block[0][1])
                if len(block) == 1 and any(
                    header.section == section and header.columns == tuple(raw_headers)
                    for header in layout.schema_headers
                ):
                    residual.append(block[0][1])
                    continue
                if stacked is not None and raw_headers and raw_headers[0] == stacked.header_label:
                    block_layout = stacked
                    stacked_seen = True
            blocks.append(
                _parse_block(
                    table_id,
                    block,
                    section,
                    approximate_markers=approximate_markers,
                    cell_error_reason=cell_error_reason,
                    stacked_headers=block_layout,
                )
            )
            continue
        i += 1
        if not stripped or is_ruler(stripped):
            continue
        if heading := match_heading(stripped):
            level, title = heading
            if level != 1:  # "#" level is the document title; skip it
                section = title
            continue
        if bullet := match_meta_bullet(stripped):
            label, value = bullet
            key = _METADATA_ALIASES.get(label.strip().lower())
            if key is not None:
                if key in metadata:
                    raise EvidenceTableParseError(
                        "invalid_structure",
                        f"{table_id}: line {i}: duplicate metadata field {key!r}",
                    )
                metadata[key] = value.strip()
                continue
        residual.append(stripped)
    if stacked is not None and not stacked_seen:
        raise EvidenceTableParseError(
            "invalid_structure",
            f"{table_id}: no table has the declared stacked header {stacked.header_label!r}",
        )

    if not any(entries for _, entries in blocks):
        raise EvidenceTableParseError(
            "invalid_structure",
            f"{table_id}: no parseable markdown table found",
        )
    return _ParsedEntries(blocks=blocks, metadata=metadata, residual=residual)


def _index_entries(
    table_id: str, entries: list[tuple[Coordinate, Cell, CellPosition]]
) -> tuple[dict[Coordinate, Cell], dict[Coordinate, CellPosition]]:
    """Cells and positions keyed by coordinate in sorted order; a repeated coordinate raises."""

    cells: dict[Coordinate, Cell] = {}
    positions: dict[Coordinate, CellPosition] = {}
    for coordinate, cell, position in sorted(entries, key=lambda entry: entry[0]):
        if coordinate in cells:
            raise EvidenceTableParseError(
                "duplicate_coordinate",
                (
                    f"{table_id}: line {position.line}: duplicate cell coordinate "
                    f"{coordinate!r} (also at line {positions[coordinate].line})"
                ),
            )
        cells[coordinate] = cell
        positions[coordinate] = position
    return cells, positions


def _parse_table(
    text: str, table_id: str, *, layout: EvidenceLayout | None = None
) -> tuple[EvidenceTable, dict[Coordinate, CellPosition]]:

    parsed = _collect_entries(
        text,
        table_id,
        approximate_markers=APPROXIMATE_MARKERS,
        cell_error_reason="invalid_structure",
        layout=layout,
    )
    axes_seen = {axes for axes, _ in parsed.blocks}
    if len(axes_seen) > 1:
        raise EvidenceTableParseError(
            "invalid_structure",
            f"{table_id}: inconsistent axes across sub-tables: {sorted(axes_seen)!r}",
        )
    cells, positions = _index_entries(
        table_id, [entry for _, entries in parsed.blocks for entry in entries]
    )
    table = EvidenceTable(
        table_id=table_id,
        source=parsed.metadata.get("source", ""),
        caption=parsed.metadata.get("caption", ""),
        conditions=parsed.metadata.get("conditions"),
        axes=next(iter(axes_seen)),
        cells=cells,
        residual_note="\n".join(parsed.residual) if parsed.residual else None,
    )
    return table, positions


def parse_table_blocks(
    text: str,
    table_id: str,
    *,
    approximate_markers: tuple[ApproximateMarker, ...] = APPROXIMATE_MARKERS,
    layout: EvidenceLayout | None = None,
) -> tuple[EvidenceBlock, ...]:
    """Parse one evidence Markdown document into blocks, one per distinct axis set.

    Unlike `parse_table_md`, sub-tables may have different axes: the cells of
    every sub-table with the same axis set form one block, and blocks come in
    the order their axis set first appears. Every other structural rule of
    `parse_table_md` applies. Two cells of one block with the same coordinate
    raise ``duplicate_coordinate``; a numeric cell that overflows to a
    non-finite float raises ``invalid_number``. ``approximate_markers`` is
    passed to `parse_cell`.
    `layout` is opt-in; undeclared blocks retain their ordinary parsing rules.
    """

    parsed = _collect_entries(
        text,
        table_id,
        approximate_markers=approximate_markers,
        cell_error_reason="invalid_number",
        layout=layout,
    )
    grouped: dict[tuple[str, ...], list[tuple[Coordinate, Cell, CellPosition]]] = {}
    for axes, entries in parsed.blocks:
        grouped.setdefault(axes, []).extend(entries)
    blocks: list[EvidenceBlock] = []
    for axes, entries in grouped.items():
        cells, positions = _index_entries(table_id, entries)
        blocks.append(EvidenceBlock(axes=axes, cells=cells, positions=positions))
    return tuple(blocks)


def load_evidence_tables(ara_dir: Path) -> list[EvidenceTable]:
    """Load all ``evidence/tables/*.md`` files under one ARA artifact directory.

    Files are globbed in sorted filename order; each file's stem becomes its
    ``table_id``. ``evidence/README.md`` (the Evidence Index) is deliberately
    not parsed here. Raises `ValueError` if ``ara_dir`` is not a directory;
    returns ``[]`` if the artifact has no ``evidence/tables`` directory.

    A table that fails to PARSE is SKIPPED with a warning naming the file and
    the parse error, not raised: one exotic table must not make the whole
    artifact unloadable (discovered on the third vendored artifact, whose
    Tables 4/6 carry ``224x224x3``-style dimension cells — written with the
    Unicode multiplication sign — that no cell format matches).
    Sound: no verdict is fabricated for a skipped table — a spec that
    references it fails loudly downstream as an unknown ``table_id``, and the
    skip is deterministic (a pure function of the file bytes). The skip is
    scoped to structural parse rejects only: read/decode failures (``OSError``,
    ``UnicodeDecodeError`` — a corrupt or non-UTF-8 file) still raise, because
    byte-level corruption is not "an exotic table format" and must keep its
    distinct loud signal.
    """

    if not ara_dir.is_dir():
        raise ValueError(f"not a directory: {ara_dir}")
    tables_dir = ara_dir / "evidence" / "tables"
    if not tables_dir.is_dir():
        logger.debug("no evidence/tables directory under %s", ara_dir)
        return []
    tables: list[EvidenceTable] = []
    for path in sorted(tables_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")  # OSError/UnicodeDecodeError stay loud
        try:
            tables.append(parse_table_md(text, table_id=path.stem))
        except ValueError as exc:
            logger.warning("skipping unparseable evidence table %s: %s", path, exc)
    return tables


def index_table_links(text: str) -> frozenset[str]:
    """Table ids an Evidence Index *text* declares (each ``tables/<id>.md`` link).

    The text-level half of `read_evidence_index`, exported so a caller that
    DERIVES an index — `evaluation._inputs`\'s table-scoped control bundle —
    can check what its derived bytes declare against the same pattern the
    reader will apply. Two spellings of this pattern is exactly how a derived
    index and the loader drift into a fail-closed compile.
    """

    return frozenset(table_link_stems(text))


def read_evidence_index(ara_dir: Path) -> frozenset[str] | None:
    """Table ids the ARA's Evidence Index (``evidence/README.md``) declares.

    The corpus marks ``evidence/README.md`` its authoritative index and warns
    that the filesystem can carry duplicate table variants the index does not
    list (unindexed duplicates dropped on disk, e.g. ``table3_fixed_coreset_size``).
    Callers that must ground table *selection* in the index
    restrict candidates to the returned set, so an unindexed
    duplicate is never offered to the model.

    Returns the set of declared table stems (each ``tables/<stem>.md`` link in the
    index), or ``None`` when there is no usable index — no ``evidence/README.md``,
    or one that declares no table links. ``None`` means *do not restrict* (fall
    back to every loaded table), so an ARA without an index is unaffected. The
    generic `load_evidence_tables` deliberately stays unfiltered; restriction is a
    caller's choice, not baked into the loader (the offline `audit` path must see
    every table).
    """

    readme = ara_dir / "evidence" / "README.md"
    if not readme.is_file():
        logger.debug("no Evidence Index at %s", readme)
        return None
    declared = index_table_links(readme.read_text(encoding="utf-8"))
    if not declared:
        logger.debug("Evidence Index %s declares no table links", readme)
        return None
    return declared


IndexUnavailableReason = Literal["absent", "no_links", "no_overlap", "no_usable_tables"]
"""Why Evidence Index restriction fell back to all loaded tables.

- ``absent``: no ``evidence/README.md`` exists;
- ``no_links``: the index exists but declares no ``tables/*.md`` links;
- ``no_overlap``: indexed table IDs match none of the loaded tables (stale);
- ``no_usable_tables``: every indexed table failed to load, so restricting
  would leave an empty candidate set.
"""


@dataclass(frozen=True)
class EvidenceSelection:
    """The result of applying the shared Evidence Index restriction policy.

    ``tables`` preserves `load_evidence_tables` order (sorted file globs).
    ``unloadable_tables`` is the sorted tuple of table ids the index declares
    but the loader did not return. ``on_disk_ids`` is every loadable on-disk
    table id — the full `load_evidence_tables` universe, independent of the
    index restriction — so the compiler's projection-shadow guard sees the
    same universe the run context derives projections against.
    ``index_used`` is ``True`` only when the
    index was usable AND matched at least one loaded table; every
    fallback-to-all case sets ``index_used=False`` and names its reason in
    ``index_reason`` (``None`` iff ``index_used``).
    """

    tables: tuple[EvidenceTable, ...]
    unloadable_tables: tuple[str, ...]
    on_disk_ids: frozenset[str]
    index_used: bool
    index_reason: IndexUnavailableReason | None


def select_evidence_tables(ara_dir: Path) -> EvidenceSelection:
    """Load an ARA's tables and apply the shared Evidence Index restriction.

    This is the single implementation of the restriction policy: ground table
    *selection* in the ARA's authoritative Evidence Index, never the
    filesystem, so unindexed duplicates (e.g. ``table3_fixed_coreset_size``)
    stay out of the candidate set. Every caller consumes this selector, so
    their candidate sets can never drift apart.

    Fails safe: with no usable index (`read_evidence_index` → ``None``), or
    one whose restriction would leave no candidates, every loaded table is
    kept and ``index_used`` is ``False`` with the reason recorded — the
    restriction is disabled (only a process-log warning), because restricting
    to nothing would abstain every claim, worse than the pre-index behavior.
    Because `read_evidence_index` returns ``None`` for both the absent and
    no-table-links cases, this function probes ``evidence/README.md``
    existence itself to distinguish them.

    The process-log warnings/info emitted here are exactly those the
    extractor has always emitted, in the same order, so routing extraction
    through this selector changes no observable logging behavior.
    """

    tables = load_evidence_tables(ara_dir)
    indexed = read_evidence_index(ara_dir)
    if indexed is None:
        reason: IndexUnavailableReason = (
            "no_links" if (ara_dir / "evidence" / "README.md").is_file() else "absent"
        )
        return EvidenceSelection(
            tables=tuple(tables),
            unloadable_tables=(),
            on_disk_ids=frozenset(t.table_id for t in tables),
            index_used=False,
            index_reason=reason,
        )
    unloadable = sorted(indexed - {t.table_id for t in tables})
    if unloadable:
        logger.warning(
            "Evidence Index declares %d table(s) that did not load (skipped as "
            "unparseable, or missing on disk): %s — claims grounded in them can only abstain",
            len(unloadable),
            unloadable,
        )
    restricted = tuple(t for t in tables if t.table_id in indexed)
    if not restricted:
        if tables:
            logger.warning(
                "Evidence Index at %s matched none of the %d loaded table(s); "
                "keeping all (index may be stale)",
                ara_dir / "evidence" / "README.md",
                len(tables),
            )
            return EvidenceSelection(
                tables=tuple(tables),
                unloadable_tables=tuple(unloadable),
                on_disk_ids=frozenset(t.table_id for t in tables),
                index_used=False,
                index_reason="no_overlap",
            )
        return EvidenceSelection(
            tables=(),
            unloadable_tables=tuple(unloadable),
            on_disk_ids=frozenset(),
            index_used=False,
            index_reason="no_usable_tables",
        )
    dropped = sorted(t.table_id for t in tables if t.table_id not in indexed)
    if dropped:
        logger.info("Evidence Index: excluding %d unindexed table(s): %s", len(dropped), dropped)
    return EvidenceSelection(
        tables=restricted,
        unloadable_tables=tuple(unloadable),
        on_disk_ids=frozenset(t.table_id for t in tables),
        index_used=True,
        index_reason=None,
    )
