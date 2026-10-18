"""Parse `logic/claims.md` documents into `Claim`s (`aratest.parser.parse_claims_md`).

Covers the Compiler's eight-field form, the older six-field form, the
research-manager dialect, and the structural rejections that keep a malformed
document from parsing into silently wrong claims.

Claim headers write a colon, a hyphen, an en dash, or an em dash after the
claim id; all four parse. A document with heading content but no recognized
claim header, or with a claim-shaped heading that no header covers, raises
instead of returning `[]`, so `[]` means only a document with no
`##`..`######` headings at all.
"""

from __future__ import annotations

from typing import Final

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from aratest.parser import parse_claims_md
from aratest.schema import Claim

CONFORMING_FIXTURE = """\
# Claims

## C01: A mechanism statement
- **Statement**: Doing X causes Y under regime R.
- **Conditions**: Regime R; untested past N.
- **Status**: supported
- **Falsification criteria**: A controlled run where doing X under R fails to yield Y.
- **Proof**: [E01, E02]
- **Evidence basis**: Table 1, Fig 2.
- **Dependencies**: none
- **Tags**: mechanism, regime-R

## C02: A claim that depends on C01
- **Statement**: Extending X to X' preserves Y.
- **Conditions**: Same regime R; with the extension X'.
- **Status**: hypothesis
- **Falsification criteria**: Under R, X' fails to produce Y.
- **Proof**: [E03]
- **Evidence basis**: Fig 4.
- **Dependencies**: [C01]
- **Tags**: extension, hypothesis
"""

_BODY: Final[str] = (
    "- **Statement**: A narrow, checkable statement.\n"
    "- **Status**: supported\n"
    "- **Falsification**: If the opposite is observed.\n"
    "- **Proof**: E01\n"
    "- **Tags**: [x]\n"
)

_SECOND_BODY: Final[str] = (
    "- **Statement**: Another narrow, checkable statement.\n"
    "- **Status**: supported\n"
    "- **Falsification**: If the opposite is observed.\n"
    "- **Proof**: E02\n"
    "- **Tags**: [y]\n"
)

_QUOTED_CLAIM: Final[str] = (
    "## C99: An example header quoted from the schema\n- **Statement**: not a real claim.\n"
)


def test_parses_conforming_minimal_fixture() -> None:
    claims = parse_claims_md(CONFORMING_FIXTURE)
    assert [c.id for c in claims] == ["C01", "C02"]
    assert claims[0].status == "supported"
    assert claims[0].proof == ["E01", "E02"]
    assert claims[0].dependencies == []
    assert claims[1].dependencies == ["C01"]
    assert "extension" in claims[1].tags


# ----- claim headers -----


@pytest.mark.parametrize("separator", [":", "\u2014", "\u2013", "-"])
def test_accepted_separators_parse(separator: str) -> None:
    text = f"# Claims\n\n## C01 {separator} A Title\n{_BODY}"
    assert [c.id for c in parse_claims_md(text)] == ["C01"]


@pytest.mark.parametrize(
    "text",
    [
        f"# Claims\n\n## C01 ~ A Title\n{_BODY}",
        f"# Claims\n\n## C01 NoSep\n{_BODY}\n## C02: T\n{_SECOND_BODY}",
        f"# Claims\n\n## C01: T\n{_BODY}\n## C02 NoSep\n{_SECOND_BODY}",
        f"# Claims\n\n### C01: T\n{_BODY}",
        f"# Claims\n\n##C01: T\n{_BODY}",
        f"# Claims\n\n## Claim 1: T\n{_BODY}",
        f"# Claims\n\n## C01: T\n{_BODY}\n## C1: Drifted\n{_SECOND_BODY}",
        f"# Claims\n\n### C01: Title\n{_BODY}\n## C02: Good\n{_SECOND_BODY}",
        f"# Claims\n\n##C01: Title\n{_BODY}\n## C02: Good\n{_SECOND_BODY}",
        f"# Claims\n\n## C01\n{_BODY}",
        f"# Claims\n\n##\nC01: T\n{_BODY}",
        "# Claims\n\n## Notes\n\nSome notes here.\n",
        f"# Claims\n\n## C01: Good\n{_BODY}##C01 Bad",
        f"# Claims\n\n## C01: A Title\n{_BODY}\n## Notes\n\nSome trailing prose.\n",
    ],
    ids=[
        "unknown-separator",
        "near-miss-first",
        "near-miss-middle",
        "depth-drift",
        "no-space",
        "renamed-prefix",
        "single-digit-beside-valid",
        "depth-drift-beside-valid",
        "no-space-beside-valid",
        "bare-id",
        "id-on-next-line",
        "lone-non-claim-heading",
        "drift-on-last-line",
        "non-claim-section-after-claim",
    ],
)
def test_unaccounted_heading_content_raises_instead_of_dropping_claims(text: str) -> None:
    with pytest.raises(ValueError):
        parse_claims_md(text)


def test_non_claim_section_before_first_claim_is_skipped() -> None:
    text = f"# Claims\n\n## Notes\n\nSome preamble prose.\n\n## C01: A Title\n{_BODY}"
    assert [c.id for c in parse_claims_md(text)] == ["C01"]


@pytest.mark.parametrize(
    ("header", "claim_id"),
    [
        ("## C01: T", "C01"),
        ("## C0123 - T", "C0123"),
        ("##\tC01\t: T", "C01"),
        ("## \t C01 \u2014 T", "C01"),
        ("## C\u0661\u0662: T", "C\u0661\u0662"),
        ("## C\uff10\uff11: T", "C\uff10\uff11"),
    ],
)
def test_claim_heading_accepts_two_or_more_decimal_digits(header: str, claim_id: str) -> None:
    """Spaces or tabs around the id, and any Unicode decimal digits, parse."""

    text = f"# Claims\n\n{header}\n{_BODY}"
    assert [c.id for c in parse_claims_md(text)] == [claim_id]


@pytest.mark.parametrize(
    "header",
    [
        "## C1: T",
        "## C\u00b2\u00b3: T",
        "## C01x: T",
        "## xC01: T",
        "## C: T",
        "## c01: T",
        "##\u00a0C01: T",
    ],
)
def test_claim_heading_rejects_other_id_shapes(header: str) -> None:
    """Short ids, non-decimal digits, surrounding text, and non-tab gaps raise."""

    with pytest.raises(ValueError):
        parse_claims_md(f"# Claims\n\n{header}\n{_BODY}")


# ----- code fences, HTML comments, and claim-free documents -----


@pytest.mark.parametrize(
    "fenced",
    [
        f"```markdown\n{_QUOTED_CLAIM}```\n",
        f"~~~\n{_QUOTED_CLAIM}~~~\n",
        f"~~~markdown\n{_QUOTED_CLAIM}~~~\n",
        f"```\n~~~\n{_QUOTED_CLAIM}```\n",
        f"~~~\n```\n{_QUOTED_CLAIM}~~~\n",
        f"```\n```markdown\n{_QUOTED_CLAIM}```\n",
    ],
    ids=[
        "backtick-with-info-string",
        "tilde",
        "tilde-with-info-string",
        "tilde-line-inside-backtick-fence",
        "backtick-line-inside-tilde-fence",
        "line-with-info-string-does-not-close",
    ],
)
def test_claim_quoted_in_a_fence_is_ignored(fenced: str) -> None:
    text = f"# Claims\n\n{fenced}\n## C01: A Title\n{_BODY}"
    assert [c.id for c in parse_claims_md(text)] == ["C01"]


@given(char=st.sampled_from(["`", "~"]), opening=st.integers(3, 8), closing=st.integers(3, 8))
def test_a_fence_closes_only_on_a_run_at_least_as_long_as_its_opening(
    char: str, opening: int, closing: int
) -> None:
    """A shorter run leaves the fence open to the end, so the real claim after it is code too."""

    text = (
        f"# Claims\n\n{char * opening}\n{_QUOTED_CLAIM}{char * closing}\n\n## C01: A Title\n{_BODY}"
    )
    expected = ["C01"] if closing >= opening else []
    assert [c.id for c in parse_claims_md(text)] == expected


@pytest.mark.parametrize("line", ["```x``` is inline code", "~~ two tildes"])
def test_a_line_that_is_not_a_fence_does_not_hide_the_claims_after_it(line: str) -> None:
    text = f"# Claims\n\n{line}\n\n## C01: A Title\n{_BODY}"
    assert [c.id for c in parse_claims_md(text)] == ["C01"]


def test_an_html_comment_between_header_and_first_bullet_is_skipped() -> None:
    """The research-manager skill writes one when it resolves a conflict. Read as
    prose, it would fail as a non-bullet line before the first field."""

    text = """\
## C01: t
<!-- RESOLVED 2026-08-25: the conflict is adjudicated path-specific. -->
- **Statement**: s
- **Status**: supported
- **Falsification**: f
- **Proof**: [E01]
- **Tags**: t
"""
    assert parse_claims_md(text)[0].statement == "s"


def test_a_claim_header_inside_an_html_comment_is_not_a_phantom_claim() -> None:
    """Comments are blanked in the same pre-pass as fenced code, so a commented-out
    claim cannot become a real one."""

    text = """\
## C01: t
- **Statement**: s
- **Status**: supported
- **Falsification**: f
- **Proof**: [E01]
- **Tags**: t

<!--
## C02: a claim that was commented out
- **Statement**: gone
-->
"""
    assert [claim.id for claim in parse_claims_md(text)] == ["C01"]


@pytest.mark.parametrize(
    "text",
    [
        "# Claims\n",
        "",
        "# Header only\n\nNo claims here.\n",
        "# Claims\n\n```\n## C99: Title\n- **Statement**: fenced, not real\n```\n",
    ],
    ids=["h1-only", "empty", "h1-and-prose", "fence-only"],
)
def test_legitimately_claim_free_documents_return_empty(text: str) -> None:
    assert parse_claims_md(text) == []


# ----- claim fields -----


def test_accepts_the_dialects_testing_status() -> None:
    """The research-manager skill writes `testing` for a claim under test."""

    text = """\
## C01: Under test
- **Statement**: s
- **Status**: testing
- **Falsification criteria**: f
- **Proof**: [E01]
- **Tags**: t
"""
    assert parse_claims_md(text)[0].status == "testing"


def test_a_non_experiment_proof_entry_parses_and_is_not_an_experiment_id() -> None:
    """`Proof` does not enforce `E{NN}`, and the relaxation is not silent.

    The entry survives parsing verbatim, and `experiment_ids` still reports only
    the ids that ARE experiment ids, so a caller cannot mistake one for the
    other.
    """

    text = """\
## C01: Pointer proof
- **Statement**: s
- **Conditions**: c
- **Status**: supported
- **Falsification criteria**: f
- **Proof**: [E01; evidence/tables/probe.md (Phase 0, pre and post)]
- **Evidence basis**: e
- **Dependencies**: none
- **Tags**: t
"""
    claim = parse_claims_md(text)[0]

    assert claim.proof == [
        "E01",
        "evidence/tables/probe.md (Phase 0, pre and post)",
    ], "the top-level `;` splits; the `,` inside the parenthetical must not"
    assert claim.experiment_ids == ("E01",)


def test_an_empty_proof_entry_still_raises() -> None:
    """The one thing `proof` still enforces."""

    with pytest.raises(ValidationError):
        Claim(
            id="C01",
            statement="s",
            status="supported",
            falsification_criteria="f",
            proof=["  "],
            tags=["t"],
        )


def test_accepts_indented_continuation_line() -> None:
    """A bullet's value may continue on the next indented line — common
    CommonMark loose-list rendering."""

    text = """\
## C01: t
- **Statement**: First half of statement
  continues on this indented line.
- **Conditions**: c
- **Status**: supported
- **Falsification criteria**: f
- **Proof**: [E01]
- **Evidence basis**: e
- **Dependencies**: none
- **Tags**: t
"""
    claim = parse_claims_md(text)[0]
    assert claim.statement == "First half of statement continues on this indented line."


def test_falsification_short_alias_parses_on_its_own() -> None:
    """The `**Falsification**` short-form (no `criteria`) is the documented
    Compiler-emitted alias for `**Falsification criteria**`. Confirm it
    parses by itself, not only as the duplicate-collision case."""

    text = """\
## C01: t
- **Statement**: s
- **Conditions**: c
- **Status**: supported
- **Falsification**: short form alone is valid
- **Proof**: [E01]
- **Evidence basis**: e
- **Dependencies**: none
- **Tags**: t
"""
    claim = parse_claims_md(text)[0]
    assert claim.falsification_criteria == "short form alone is valid"


@pytest.mark.parametrize(
    ("bullet", "expected"),
    [
        ("- **Dependencies**: none\n", []),
        ("- **Dependencies**: \u2014\n", []),
        ("", []),
        ("- **Dependencies**: [C01, C\u0661\u0662]\n", ["C01", "C\u0661\u0662"]),
        # A lone hyphen is too ambiguous to read as empty: the author is told
        # to write `none` or an em dash, or to omit the bullet.
        ("- **Dependencies**: -\n", None),
        ("- **Dependencies**: [C1]\n", None),
        ("- **Dependencies**: [C01x]\n", None),
        ("- **Dependencies**: [E01]\n", None),
    ],
    ids=[
        "none",
        "em-dash",
        "omitted",
        "two-ids",
        "lone-hyphen",
        "short-id",
        "suffixed-id",
        "experiment-id",
    ],
)
def test_dependencies_are_claim_ids_or_an_empty_sentinel(
    bullet: str, expected: list[str] | None
) -> None:
    text = f"# Claims\n\n## C03: T\n{_BODY}{bullet}"
    if expected is None:
        with pytest.raises(ValidationError):
            parse_claims_md(text)
    else:
        assert parse_claims_md(text)[0].dependencies == expected


def test_omitted_conditions_and_evidence_basis_default_to_none() -> None:
    """A claim missing both the
    `**Conditions**` and `**Evidence basis**` bullets must parse cleanly,
    with both fields `None`. This is the older six-field shape."""

    text = """\
## C01: t
- **Statement**: s
- **Status**: supported
- **Falsification criteria**: f
- **Proof**: [E01]
- **Dependencies**: none
- **Tags**: t
"""
    claim = parse_claims_md(text)[0]
    assert claim.conditions is None
    assert claim.evidence_basis is None


@pytest.mark.parametrize(
    ("text", "error"),
    [
        pytest.param(f"## C01: T\n{_BODY}- **Mystery**: ?\n", ValueError, id="unknown-field"),
        pytest.param(
            # `extensions` is a closed vocabulary: admitting the dialect must
            # not open a silent sink for an unmodeled field.
            f"## C01: T\n{_BODY}- **Last revised**: 2026-08-25\n- **Mystery**: ?\n",
            ValueError,
            id="unknown-field-beside-dialect-bullets",
        ),
        pytest.param(
            # Stray text after a blank line must not be glued onto the last bullet.
            f"## C01: T\n{_BODY}\nTrailing prose that does not belong to any bullet.\n",
            ValueError,
            id="trailing-prose-after-blank-line",
        ),
        pytest.param(
            f"## C01: T\n- **Statement**: first\n{_BODY}", ValueError, id="duplicate-field"
        ),
        pytest.param(
            # `Falsification` and `Falsification criteria` both map to one field.
            f"## C01: T\n{_BODY}- **Falsification criteria**: long form\n",
            ValueError,
            id="duplicate-falsification-alias",
        ),
        pytest.param(
            f"## C01: T\n{_BODY}- **Last revised**: 2026-08-25\n- **Last revised**: 2026-08-26\n",
            ValueError,
            id="duplicate-annotation-bullet",
        ),
        pytest.param(
            f"## C01: T\n{_BODY}\n## C01: T\n{_SECOND_BODY}", ValueError, id="duplicate-claim-id"
        ),
        pytest.param(
            f"## C01: T\n{_BODY.replace('E01', '[E01, E02')}",
            ValueError,
            id="unclosed-bracketed-list",
        ),
        pytest.param(
            # A pointer proof may carry a balanced inner `[...]`, never an unbalanced one.
            f"## C01: T\n{_BODY.replace('E01', '[docs/a.md [§4; docs/b.md]')}",
            ValueError,
            id="unbalanced-inner-bracket",
        ),
        pytest.param(
            # The bullet is omittable, not emptyable.
            f"## C01: T\n- **Conditions**:\n{_BODY}",
            ValidationError,
            id="present-but-empty-conditions",
        ),
        pytest.param(
            f"## C01: T\n- **Evidence basis**:\n{_BODY}",
            ValidationError,
            id="present-but-empty-evidence-basis",
        ),
    ],
)
def test_a_malformed_claim_block_raises(text: str, error: type[ValueError]) -> None:
    with pytest.raises(error):
        parse_claims_md(text)


# ----- the research-manager dialect -----
#
# Every fixture below is a SHAPE the research-manager skill writes in
# `logic/claims.md`, reduced to the smallest claim that carries it. Without
# the dialect, each one would abort the parse of the whole document.


def test_a_compiler_written_claim_carries_no_dialect_fields() -> None:
    """The dialect must be inert on the Compiler form: both new fields default to empty."""

    text = """\
## C01: t
- **Statement**: s
- **Conditions**: c
- **Status**: supported
- **Falsification criteria**: f
- **Proof**: [E01, E02]
- **Evidence basis**: e
- **Dependencies**: none
- **Tags**: t
"""
    claim = parse_claims_md(text)[0]

    assert claim.sources == []
    assert claim.extensions == {}
    assert claim.proof == ["E01", "E02"], "the Compiler's comma list is unchanged"


def test_sources_sub_list_becomes_one_entry_per_item() -> None:
    text = """\
## C01: t
- **Statement**: s
- **Status**: supported
- **Falsification**: f
- **Proof**: [E01]
- **Sources**:
  - `0/4 log per-example outputs ← notes/probe.md §Headline «no logs ship» [result]`
  - `32-artifact corpus ← notes/probe.md frontmatter «depth-1, 32 artifacts» [input]`
- **Tags**: t
"""
    claim = parse_claims_md(text)[0]

    assert claim.sources == [
        "0/4 log per-example outputs ← notes/probe.md §Headline «no logs ship» [result]",
        "32-artifact corpus ← notes/probe.md frontmatter «depth-1, 32 artifacts» [input]",
    ]


def test_an_inline_sources_semicolon_inside_a_quote_does_not_split_the_entry() -> None:
    """An inline `Sources` value can put a
    `;` inside an entry's `«quote»`. A naive split cuts the entry in half."""

    text = """\
## C01: t
- **Statement**: s
- **Status**: supported
- **Falsification**: f
- **Proof**: [E01]
- **Sources**: [300 ← trace.yaml:230 «300 rows; byte-identical across two» [result]; \
DISTINCT ← docs/metrics.md:45 «computed over DISTINCT call_ids» [input]]
- **Tags**: t
"""
    claim = parse_claims_md(text)[0]

    assert claim.sources == [
        "300 ← trace.yaml:230 «300 rows; byte-identical across two» [result]",
        "DISTINCT ← docs/metrics.md:45 «computed over DISTINCT call_ids» [input]",
    ]


def test_an_empty_inline_sources_list_is_empty_not_a_one_entry_list() -> None:
    text = """\
## C01: t
- **Statement**: s
- **Status**: supported
- **Falsification**: f
- **Proof**: [E01]
- **Sources**: []
- **Tags**: t
"""
    assert parse_claims_md(text)[0].sources == []


def test_annotation_bullets_land_in_extensions_under_their_labels() -> None:
    text = """\
## C01: t
- **Statement**: s
- **Status**: testing
- **Falsification**: f
- **Proof**: [E01]
- **Provenance**: ai-executed
- **Tags**: t
- **Last revised**: 2026-08-25 (2026-08-25_001#1)
- **Crystallized via**: empirical-resolution + artifact-commitment
- **From staging**: S12
- **Note**: re-tagged (2026-08-18) — unchanged, and now policy-relative.
"""
    claim = parse_claims_md(text)[0]

    assert claim.provenance == "ai-executed"
    assert claim.extensions == {
        "last revised": "2026-08-25 (2026-08-25_001#1)",
        "crystallized via": "empirical-resolution + artifact-commitment",
        "from staging": "S12",
        "note": "re-tagged (2026-08-18) — unchanged, and now policy-relative.",
    }


def test_a_parenthetical_qualifier_after_the_label_is_a_bullet_not_prose() -> None:
    """`- **Taste** (optional):` is what the skill writes. Read as prose, it would
    be silently glued onto `Tags` as a continuation line."""

    text = """\
## C01: t
- **Statement**: s
- **Status**: supported
- **Falsification**: f
- **Proof**: [E01]
- **Tags**: t
- **Taste** (optional):
  - [2026-08-01] `endorse` on `claim` — user approved crystallizing this.
"""
    claim = parse_claims_md(text)[0]

    assert claim.tags == ["t"], "the qualifier bullet must not leak into Tags"
    assert "taste" in claim.extensions
    assert "endorse" in claim.extensions["taste"]


def test_a_proof_sub_list_is_the_list_and_its_commas_are_not_separators() -> None:
    """The sub-list already delimits the entries, so comma-splitting them would
    shred an entry that contains a comma."""

    text = """\
## C01: t
- **Statement**: s
- **Status**: supported
- **Falsification**: f
- **Proof**:
  - `git:1a2b3c4` — enforcement added, and the 76 red tests it produced
    across four fixture files.
  - `tests/test_component_identity.py`
- **Tags**: t
"""
    claim = parse_claims_md(text)[0]

    assert claim.proof == [
        "`git:1a2b3c4` — enforcement added, and the 76 red tests it produced "
        "across four fixture files.",
        "tests/test_component_identity.py",
    ]
