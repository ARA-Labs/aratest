"""Tests for `aratest.evidence`: the cell parser, the table parser, and the directory loader.

Every table is written inline in the shape of an ARA's evidence files.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aratest.evidence import (
    BestAverageValue,
    Cell,
    Coordinate,
    EvidenceTableParseError,
    displayed_decimals,
    load_evidence_tables,
    parse_cell,
    parse_table_blocks,
    parse_table_md,
    read_evidence_index,
    select_evidence_tables,
    split_table_row,
    table_cell_positions,
)


def coord(axes: dict[str, str]) -> Coordinate:
    """Build a sorted-coordinate tuple from an axis->value mapping."""

    return tuple(sorted(axes.items()))


@contextmanager
def _ara(tables: dict[str, str], readme: str | None = None) -> Iterator[Path]:
    """An ARA directory holding `tables` under `evidence/tables/` and an optional index."""

    with TemporaryDirectory() as directory:
        root = Path(directory)
        tables_dir = root / "evidence" / "tables"
        tables_dir.mkdir(parents=True)
        for name, text in tables.items():
            (tables_dir / f"{name}.md").write_text(text, encoding="utf-8")
        if readme is not None:
            (root / "evidence" / "README.md").write_text(readme, encoding="utf-8")
        yield root


_SIMPLE: str = "| k | acc |\n|---|---|\n| 1 | 2.0 |\n"

_PAIRED: str = (
    "# Table 2: Correlation\n"
    "- **Source**: Table 2, Section 4.1\n"
    '- **Caption**: "Correlation of ID metrics with OOD accuracy."\n'
    "- **Conditions**: 75 models; ID dataset = ImageNet\n"
    "\n"
    "| Element | OOD | ImgN-v2 R² | ImgN-v2 PEA | ImgN-R R² | ImgN-R PEA |\n"
    "|---|---|---|---|---|---|\n"
    "| Top1 | Top1 | 0.962 | 0.980 | 0.020 | 0.140 |\n"
    "| LCA | Top1 | 0.339 | 0.582 | 0.779 | 0.883 |\n"
    "| Top1 | Top5 | 0.889 | 0.943 | 0.004 | 0.060 |\n"
)

_SECTIONED: str = (
    "# Table 2: Main results\n"
    "- **Source**: Table 2\n"
    "\n"
    "## F-MNIST\n"
    "\n"
    "| k | Uniform | LBCS (ours) |\n"
    "|---|---|---|\n"
    "| 1000 | 76.5±1.8 | **79.7±0.7** |\n"
    "| 2000 | 79.8±2.1 | 82.8±0.4 |\n"
    "\n"
    "---\n"
    "\n"
    "## SVHN\n"
    "\n"
    "| k | Uniform | LBCS (ours) |\n"
    "|---|---|---|\n"
    "| 1000 | 66.7±2.6 | 70.6±0.3 |\n"
    "\n"
    "**Notes**: Values are mean ± std over 10 repetitions.\n"
)


# ---------------------------------------------------------------------------
# Cell parser
# ---------------------------------------------------------------------------


class TestParseCell:
    @pytest.mark.parametrize(
        ("raw", "best", "average"),
        [
            ("24.8 / 20.0", 24.8, 20.0),
            ("24 / 20", 24.0, 20.0),
            ("-1e2 / +2.5", -100.0, 2.5),
            ("**24.8 / 20.0**", 24.8, 20.0),
        ],
    )
    def test_best_average_pair(self, raw: str, best: float, average: float) -> None:
        c = parse_cell(raw, cell_format="best_average")
        assert c == Cell(
            raw=raw,
            value=None,
            std=None,
            approximate=False,
            count=None,
            best_average=BestAverageValue(best=best, average=average),
        )

    @pytest.mark.parametrize("marker", ["~", "≈"])
    def test_approximate_best_average_retains_components_without_scalar(self, marker: str) -> None:
        raw = f"{marker}24.8 / 20.0"
        text = f"| Model | Accuracy Best / Average |\n|---|---|\n| A | {raw} |\n"
        (cell,) = parse_table_md(text, table_id="result").cells.values()
        assert cell.best_average == BestAverageValue(best=24.8, average=20.0)
        assert (cell.raw, cell.approximate, cell.value, cell.std, cell.count) == (
            raw,
            True,
            None,
            None,
            None,
        )

    def test_best_average_format_has_no_single_precision(self) -> None:
        """A named pair is not one comparable scalar in either direction."""

        assert displayed_decimals("24.8 / 20.0", cell_format="best_average") is None

    @pytest.mark.parametrize("raw", ["24.8 /", "24.8 / 20.0 / 19.0", "24.8 / average"])
    def test_malformed_best_average_pair_soft_relaxes_to_label(self, raw: str) -> None:
        c = parse_cell(raw, cell_format="best_average")
        assert (c.value, c.best_average, c.raw) == (None, None, raw)

    @pytest.mark.parametrize("raw", ["1e400 / 2.0", "2.0 / -1e400"])
    def test_non_finite_best_average_component_is_rejected(self, raw: str) -> None:
        with pytest.raises(ValueError):
            parse_cell(raw, cell_format="best_average")

    @pytest.mark.parametrize(
        ("best", "average"),
        [(float("inf"), 2.0), (1.0, float("-inf")), (float("nan"), 2.0), (1.0, float("nan"))],
    )
    def test_best_average_value_rejects_non_finite_components(
        self, best: float, average: float
    ) -> None:
        with pytest.raises(ValueError):
            BestAverageValue(best=best, average=average)

    @pytest.mark.parametrize(
        ("value", "std", "approximate", "count"),
        [
            (1.0, None, False, None),
            (None, 0.1, False, None),
            (None, None, False, (1, 2)),
        ],
    )
    def test_best_average_cell_carries_no_scalar_representation(
        self,
        value: float | None,
        std: float | None,
        approximate: bool,
        count: tuple[int, int] | None,
    ) -> None:
        with pytest.raises(ValueError):
            Cell(
                raw="24.8 / 20.0",
                value=value,
                std=std,
                approximate=approximate,
                count=count,
                best_average=BestAverageValue(best=24.8, average=20.0),
            )

    @pytest.mark.parametrize(
        ("raw", "fields", "decimals"),
        [
            ("0.903", (0.903, None, False, None), 3),
            ("1935", (1935.0, None, False, None), 0),
            ("1.2e-3", (0.0012, None, False, None), 4),
            ("1e5", (100000.0, None, False, None), -5),
            ("76.9±2.5", (76.9, 2.5, False, None), 1),
            ("76.9 ± 2.5", (76.9, 2.5, False, None), 1),
            ("≈957", (957.0, None, True, None), 0),
            ("12 / 40", (None, None, False, (12, 40)), None),
            ("4/11", (None, None, False, (4, 11)), None),
            ("**79.7**", (79.7, None, False, None), 1),
            ("**89.98 (68.53%)**", (89.98, None, False, None), 2),
            ("89.98 (68.53%)", (89.98, None, False, None), 2),
            ("1935*", (1935.0, None, False, None), 0),
            ("93.2%", (93.2, None, False, None), 1),
            ("957 (approx.)", (957.0, None, True, None), 0),
            ("957 (Estimated)", (957.0, None, True, None), 0),
            ("957 (best)", (957.0, None, False, None), 0),
            ("n/a", (None, None, False, None), None),
        ],
    )
    def test_cell_formats_agree_on_fields_and_displayed_precision(
        self,
        raw: str,
        fields: tuple[float | None, float | None, bool, tuple[int, int] | None],
        decimals: int | None,
    ) -> None:
        c = parse_cell(raw)
        assert (c.value, c.std, c.approximate, c.count) == fields
        assert c.raw == raw
        assert displayed_decimals(raw) == decimals

    @pytest.mark.parametrize("token", ["—", "–", "-", "", "   "])  # noqa: RUF001
    def test_missing_tokens(self, token: str) -> None:
        c = parse_cell(token)
        assert (c.value, c.std, c.approximate, c.count) == (None, None, False, None)
        assert displayed_decimals(token) is None

    @pytest.mark.parametrize(
        ("raw", "expected_value"),
        [
            ("32,185", 32185.0),
            ("1,234,567.5", 1234567.5),
            # Commas that are not thousands groups must not fabricate a 123.0.
            ("3,50", None),
            ("1,2,3", None),
            ("0,1", None),
            ("0,123", None),
            ("1234,567", None),
            ("-1,234", -1234.0),
            ("1,2345", None),
            ("0, 100, 145", None),
            # A delta arrow annotates the value; a bare arrow is not a number.
            ("63.4 ↑2.3", 63.4),
            ("48.5 ↓1.2", 48.5),
            ("**89.9 ↑3.1**", 89.9),
            ("63.4 ↑", None),
            ("١٢.5", 12.5),
            ("nan", None),
            ("inf", None),
            ("1_000", None),
            ("1.", None),
            ("1e", None),
            ("0x10", None),
            ("1.5.2", None),
            ("5 (a) (b)", None),
            ("5 (a, b)", 5.0),
        ],
    )
    def test_number_grammar_boundaries(self, raw: str, expected_value: float | None) -> None:
        """Only the numeric grammar's spellings become a value; the rest are labels."""

        cell = parse_cell(raw)
        assert (cell.value, cell.std, cell.count, cell.raw) == (expected_value, None, None, raw)

    @pytest.mark.parametrize(("raw", "value"), [("−0.37", -0.37), ("−22.06", -22.06)])  # noqa: RUF001
    def test_unicode_minus_normalized(self, raw: str, value: float) -> None:
        assert parse_cell(raw).value == value

    @pytest.mark.parametrize(
        "raw",
        [
            "224×224×3",  # noqa: RUF001
            "3×10^5",  # noqa: RUF001
            "Mao et al. (2023)",
            "Full precision (32-bit)",
            "42.1/20.3/39.4",
            "p > .01",
            "12..5",
            "3.4±",
            "76.9±2.5±0.1",
        ],
    )
    def test_digit_bearing_non_format_cell_is_label_not_error(self, raw: str) -> None:
        c = parse_cell(raw)
        assert (c.value, c.std, c.count) == (None, None, None)
        assert c.raw == raw

    @pytest.mark.parametrize("marker", ["~", "≈"])
    @pytest.mark.parametrize(
        ("number", "value", "std", "decimals"),
        [
            ("0.05", 0.05, None, 2),
            (" .05 ", 0.05, None, 2),
            ("\u22120.05", -0.05, None, 2),
            ("5.0e-2", 0.05, None, 3),
            ("0.05%", 0.05, None, 2),
            ("0.05 ± 0.01", 0.05, 0.01, 2),
            ("0.05*", 0.05, None, 2),
        ],
    )
    def test_approximate_numbers_keep_value_spread_and_precision(
        self, marker: str, number: str, value: float, std: float | None, decimals: int
    ) -> None:
        raw = f"**{marker}{number}**"
        cell = parse_cell(raw)
        assert (cell.value, cell.std, cell.approximate, cell.raw) == (value, std, True, raw)
        assert displayed_decimals(raw) == decimals

    def test_approximate_numbers_survive_both_table_parsers(self) -> None:
        text = "| Method | p-value |\n|---|---|\n| Ours | ~0.05 |\n"
        coordinate = (("Method", "Ours"), ("column", "p-value"))
        table_cell = parse_table_md(text, "results").cells[coordinate]
        block_cell = parse_table_blocks(text, "results")[0].cells[coordinate]
        assert table_cell == block_cell
        assert (table_cell.value, table_cell.approximate) == (0.05, True)

    @pytest.mark.parametrize("raw", ["~0.05 to 0.10", "~1.5.2", "~1e", "~~0.05"])
    def test_approximation_does_not_make_malformed_numbers_comparable(self, raw: str) -> None:
        cell = parse_cell(raw)
        assert cell.value is None
        assert cell.approximate
        assert displayed_decimals(raw) is None

    @pytest.mark.parametrize("marker", ["", "~", "≈"])
    @pytest.mark.parametrize("number", ["1e400", "-1e400", "1e400%", "2.0±1e400", "0.05 ± 1e400"])
    def test_non_finite_overflow_is_rejected(self, marker: str, number: str) -> None:
        """An approximation marker does not admit a value that overflows."""

        with pytest.raises(ValueError):
            parse_cell(f"{marker}{number}")


finite_floats = st.floats(allow_nan=False, allow_infinity=False, width=32)
nonneg_floats = st.floats(min_value=0, allow_nan=False, allow_infinity=False, width=32)
_DIGITS = st.text(alphabet="0123456789", min_size=1, max_size=12)


@st.composite
def _decimal_texts(draw: st.DrawFn) -> tuple[str, str, int]:
    """A finite decimal as a cell writes it, its plain spelling, and its precision.

    The cell spelling may group the integer part with thousands commas and may
    carry a sign, a fraction, an exponent, and a percent sign. The plain
    spelling drops the commas and the percent sign.
    """

    sign = draw(st.sampled_from(["", "-", "+"]))
    integer = draw(_DIGITS)
    fraction = draw(st.none() | _DIGITS)
    exponent = draw(st.none() | st.integers(min_value=-20, max_value=20))
    grouped = draw(st.booleans()) and int(integer[0]) != 0
    digits = integer
    if grouped:
        head = len(integer) % 3 or 3
        groups = [integer[:head]] + [
            integer[index : index + 3] for index in range(head, len(integer), 3)
        ]
        digits = ",".join(groups)
    body = f"{digits}.{fraction}" if fraction is not None else digits
    plain_body = f"{integer}.{fraction}" if fraction is not None else integer
    exponent_text = f"e{exponent}" if exponent is not None else ""
    percent = draw(st.sampled_from(["", "%"]))
    decimals = (len(fraction) if fraction is not None else 0) - (exponent or 0)
    return (
        f"{sign}{body}{exponent_text}{percent}",
        f"{sign}{plain_body}{exponent_text}",
        decimals,
    )


class TestParseCellProperties:
    @given(number=_decimal_texts(), spread=st.none() | _decimal_texts())
    def test_reported_decimals_parse_to_their_value_and_precision(
        self, number: tuple[str, str, int], spread: tuple[str, str, int] | None
    ) -> None:
        """A reported decimal, alone or as `mean ± std`, reads back exactly.

        The value is the decimal the text spells, with thousands commas and the
        percent unit dropped, and the precision is the printed quantum of the
        mean.
        """

        text, plain, decimals = number
        if spread is not None:
            text = f"{text} ± {spread[0]}"
        cell = parse_cell(text)
        assert cell.value == float(Decimal(plain))
        assert cell.std == (float(Decimal(spread[1])) if spread is not None else None)
        assert displayed_decimals(text) == decimals

    @given(mean=finite_floats, std=nonneg_floats, bold=st.booleans(), approx=st.booleans())
    def test_mean_std_roundtrip(self, mean: float, std: float, bold: bool, approx: bool) -> None:
        s = f"{mean}±{std}"
        if approx:
            s = f"≈{s}"
        if bold:
            s = f"**{s}**"
        c = parse_cell(s)
        assert c.value == pytest.approx(mean)
        assert c.std == pytest.approx(std)
        assert c.approximate is approx
        assert c.count is None
        assert c.raw == s

    @given(value=finite_floats, percent=st.booleans())
    def test_plain_number_roundtrip(self, value: float, percent: bool) -> None:
        c = parse_cell(f"{value}%" if percent else f"{value}")
        assert c.value == pytest.approx(value)
        assert c.std is None and c.count is None

    @given(
        num=st.integers(min_value=0, max_value=10**6), den=st.integers(min_value=0, max_value=10**6)
    )
    def test_count_roundtrip(self, num: int, den: int) -> None:
        assert parse_cell(f"{num} / {den}").count == (num, den)

    @given(text=st.text(max_size=40))
    def test_never_raises_anything_but_value_error(self, text: str) -> None:
        try:
            cell = parse_cell(text)
        except ValueError:
            return
        assert isinstance(cell, Cell)


# ---------------------------------------------------------------------------
# Table parser: axes, metadata, and cells
# ---------------------------------------------------------------------------


class TestParseTable:
    def test_split_key_and_paired_headers_become_group_and_measure_axes(self) -> None:
        t = parse_table_md(_PAIRED, table_id="table2_correlation")

        assert t.axes == ("Element", "OOD", "group", "measure")
        assert t.source == "Table 2, Section 4.1"
        assert t.conditions == "75 models; ID dataset = ImageNet"
        assert len(t.cells) == 3 * 4
        lca = coord({"Element": "LCA", "OOD": "Top1", "group": "ImgN-R", "measure": "PEA"})
        assert t.cells[lca].value == 0.883

    def test_sections_become_a_section_axis_and_notes_stay_residual(self) -> None:
        t = parse_table_md(_SECTIONED, table_id="table2_main_results")

        assert t.axes == ("column", "k", "section")
        assert len(t.cells) == 6
        lbcs = t.cells[coord({"section": "F-MNIST", "k": "1000", "column": "LBCS (ours)"})]
        assert (lbcs.value, lbcs.std, lbcs.raw) == (79.7, 0.7, "**79.7±0.7**")
        svhn = t.cells[coord({"section": "SVHN", "k": "1000", "column": "Uniform"})]
        assert (svhn.value, svhn.std) == (66.7, 2.6)
        assert t.residual_note is not None
        assert t.conditions is None

    def test_header_arrows_and_row_key_emphasis_are_not_identity(self) -> None:
        text = (
            "| Model | ImgN LCA ↓ | ImgN-R Top1 ↑ |\n"
            "|---|---|---|\n"
            "| ResNet18 | 6.643 | 0.2 |\n"
            "| **CLIP_RN50** | 5.0 | 0.562 |\n"
        )
        t = parse_table_md(text, table_id="tbl")

        assert t.axes == ("Model", "column")
        assert t.cells[coord({"Model": "ResNet18", "column": "ImgN LCA"})].value == 6.643
        assert t.cells[coord({"Model": "CLIP_RN50", "column": "ImgN-R Top1"})].value == 0.562

    def test_experimental_conditions_alias_fills_conditions(self) -> None:
        text = "- **Source**: Table 3\n- **Experimental conditions**: fixed size\n\n" + _SIMPLE
        t = parse_table_md(text, table_id="tbl")
        assert (t.source, t.conditions) == ("Table 3", "fixed size")

    def test_count_fractions_under_a_two_column_key(self) -> None:
        text = (
            "| LLaVA using | ε | any | first |\n"
            "|---|---|---|---|\n"
            "| CLIP | 4/255 | 12 / 40 | 3 / 40 |\n"
            "| CLIP | 8/255 | 20 / 40 | 9 / 40 |\n"
        )
        t = parse_table_md(text, table_id="tbl")

        assert t.axes == ("LLaVA using", "column", "ε")
        c = t.cells[coord({"LLaVA using": "CLIP", "ε": "4/255", "column": "any"})]
        assert (c.count, c.value, c.best_average) == ((12, 40), None, None)

    def test_exact_best_average_header_types_decimal_and_integer_pairs(self) -> None:
        text = (
            "| Model | Accuracy Best / Average ↑ | Count |\n"
            "|---|---|---|\n"
            "| A | 24.8 / 20.0 | 24 / 20 |\n"
            "| B | 30 / 25 | 30 / 25 |\n"
        )
        table = parse_table_md(text, table_id="tbl")

        decimal_pair = table.cells[coord({"Model": "A", "column": "Accuracy Best / Average"})]
        assert decimal_pair.best_average == BestAverageValue(best=24.8, average=20.0)
        assert (decimal_pair.value, decimal_pair.std, decimal_pair.count) == (None, None, None)
        integer_pair = table.cells[coord({"Model": "B", "column": "Accuracy Best / Average"})]
        assert integer_pair.best_average == BestAverageValue(best=30.0, average=25.0)
        assert integer_pair.count is None
        standard_count = table.cells[coord({"Model": "A", "column": "Count"})]
        assert (standard_count.count, standard_count.best_average) == ((24, 20), None)

    @pytest.mark.parametrize(
        "header",
        ["Accuracy Best / average", "Accuracy Best/Average", "Accuracy Best / Average value"],
    )
    def test_near_match_best_average_header_soft_relaxes_decimal_pair(self, header: str) -> None:
        text = f"| Model | {header} |\n|---|---|\n| A | 24.8 / 20.0 |\n"
        (cell,) = parse_table_md(text, table_id="tbl").cells.values()
        assert (cell.value, cell.best_average) == (None, None)

    def test_unparseable_data_cell_soft_relaxes_to_label(self) -> None:
        text = "| k | acc |\n|---|---|\n| 1 | 3.4± |\n"
        (cell,) = parse_table_md(text, table_id="tbl").cells.values()
        assert (cell.value, cell.std, cell.raw) == (None, None, "3.4±")

    def test_escaped_pipe_in_header(self) -> None:
        text = "| k | note\\|d |\n|---|---|\n| 1 | 2.0 |\n"
        t = parse_table_md(text, table_id="tbl")
        assert t.cells[coord({"k": "1", "column": "note|d"})].value == 2.0

    @pytest.mark.parametrize("text", [_PAIRED, _SECTIONED], ids=["paired", "sectioned"])
    def test_cell_positions_point_back_at_raw_cell_text(self, text: str) -> None:
        table = parse_table_md(text, "tbl")
        positions = table_cell_positions(text, "tbl")
        lines = text.splitlines()

        assert positions.keys() == table.cells.keys()
        for coordinate, position in positions.items():
            row = split_table_row(lines[position.line - 1])
            assert row[position.column] == table.cells[coordinate].raw

    @pytest.mark.parametrize("text", [_PAIRED, _SECTIONED], ids=["paired", "sectioned"])
    def test_same_bytes_same_structures_in_sorted_order(self, text: str) -> None:
        first = parse_table_md(text, table_id="tbl")
        second = parse_table_md(text, table_id="tbl")
        assert first == second
        assert list(first.cells) == sorted(first.cells)


class TestRejectLoudly:
    @pytest.mark.parametrize(
        ("text", "reason"),
        [
            ("# Title\n- **Source**: x\n", "invalid_structure"),
            ("| a | b |\n|---|---|\n| 1 | 2 | 3 |\n", "ragged_row"),
            ("| a | b |\n| 1 | 2 |\n| 3 | 4 |\n", "invalid_structure"),
            ("| k | acc | acc |\n|---|---|---|\n| 1 | 2 | 3 |\n", "invalid_structure"),
            ("## S\n\n| section | a |\n|---|---|\n| x | 2.0 |\n", "invalid_structure"),
            (
                "## S1\n\n| k | a |\n|---|---|\n| 1 | 2.0 |\n\n"
                "## S2\n\n| j | a |\n|---|---|\n| 1 | 2.0 |\n",
                "invalid_structure",
            ),
            (
                "## S\n\n| k | a |\n|---|---|\n| 1 | 2.0 |\n\n"
                "## S\n\n| k | a |\n|---|---|\n| 1 | 3.0 |\n",
                "duplicate_coordinate",
            ),
        ],
        ids=[
            "no-table",
            "ragged-row",
            "bad-separator",
            "duplicate-headers",
            "section-axis-collision",
            "inconsistent-sub-table-axes",
            "duplicate-coordinate",
        ],
    )
    def test_malformed_table_is_rejected_with_its_reason(self, text: str, reason: str) -> None:
        with pytest.raises(EvidenceTableParseError) as raised:
            parse_table_md(text, table_id="tbl")
        assert raised.value.reason == reason


# ---------------------------------------------------------------------------
# Directory loader and the Evidence Index
# ---------------------------------------------------------------------------


class TestLoader:
    def test_loader_returns_parseable_tables_in_sorted_order_and_skips_the_rest(self) -> None:
        tables = {"b_second": _SIMPLE, "a_first": _PAIRED, "c_broken": "no table here\n"}
        with _ara(tables) as root:
            ids = [t.table_id for t in load_evidence_tables(root)]
        assert ids == ["a_first", "b_second"]

    def test_loader_without_tables_dir_is_empty_and_a_missing_dir_is_rejected(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assert load_evidence_tables(root) == []
            with pytest.raises(ValueError):
                load_evidence_tables(root / "nope")

    def test_loader_decode_failure_stays_loud(self) -> None:
        """A non-UTF-8 file is corruption, not an exotic table to skip."""

        with _ara({}) as root:
            (root / "evidence" / "tables" / "corrupt.md").write_bytes(b"# T\n\xff\xfe garbage")
            with pytest.raises(UnicodeDecodeError):
                load_evidence_tables(root)


class TestEvidenceIndex:
    @pytest.mark.parametrize(
        ("readme", "declared"),
        [
            ("[a](tables/a.md)\n", frozenset({"a"})),
            (
                "| [tables/a.md](tables/a.md) | x |\n| [b](tables/b.md) | y |\n",
                frozenset({"a", "b"}),
            ),
            ("[deep](path/tables/deep.md)\n", frozenset({"deep"})),
            ("[x](subtables/x.md)\n", None),
            ("[f](figures/f.md)\n", None),
            ("# Evidence Index\n\nNo tables here.\n", None),
        ],
        ids=["plain", "table-rows", "nested-path", "subtables-prefix", "figures", "no-links"],
    )
    def test_index_declares_exactly_its_tables_links(
        self, readme: str, declared: frozenset[str] | None
    ) -> None:
        with _ara({}, readme=readme) as root:
            assert read_evidence_index(root) == declared

    def test_no_readme_means_no_index(self) -> None:
        with _ara({}) as root:
            assert read_evidence_index(root) is None

    def test_selection_keeps_only_indexed_tables_and_names_unloadable_ones(self) -> None:
        readme = "[a](tables/a.md)\n[c](tables/c.md)\n[gone](tables/gone.md)\n"
        with _ara({"a": _SIMPLE, "b": _SIMPLE, "c": "no table\n"}, readme=readme) as root:
            selection = select_evidence_tables(root)

        assert selection.index_used is True
        assert selection.index_reason is None
        assert [t.table_id for t in selection.tables] == ["a"]
        assert selection.unloadable_tables == ("c", "gone")
        assert selection.on_disk_ids == frozenset({"a", "b"})

    @pytest.mark.parametrize(
        ("readme", "reason"),
        [(None, "absent"), ("no links\n", "no_links"), ("[z](tables/z.md)\n", "no_overlap")],
    )
    def test_selection_falls_back_to_every_table_without_a_usable_index(
        self, readme: str | None, reason: str
    ) -> None:
        with _ara({"a": _SIMPLE, "b": _SIMPLE}, readme=readme) as root:
            selection = select_evidence_tables(root)

        assert selection.index_used is False
        assert selection.index_reason == reason
        assert [t.table_id for t in selection.tables] == ["a", "b"]

    def test_selection_with_no_loadable_indexed_table_is_empty(self) -> None:
        with _ara({"a": "no table\n"}, readme="[a](tables/a.md)\n") as root:
            selection = select_evidence_tables(root)

        assert (selection.tables, selection.index_used, selection.index_reason) == (
            (),
            False,
            "no_usable_tables",
        )
