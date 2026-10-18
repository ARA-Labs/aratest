"""Widen-value classifier of the `comparative` relation.

`classify_widen_text` decides whether a `widen` value that flips a claim's
relation was honestly carved out by the claim's own text ("declared" →
`documented_boundary`), silently swept under an open/universal scope
("undeclared" → `over_claim`), or neither can be confidently established
("ambiguous" → the relation abstains to `inconclusive`, never a false
fault). It imports only the standard library.

Decision rule, evaluated over the **ground text** — the claim's conditions
when present, else its statement (`widen_ground`):

1. **Explicit exclusion** — the value is named in the ground text with an
   exclusion cue ("except", "excluding", "not", "without", …) within a
   small token window (5 tokens before / 3 after) → ``"declared"``. A bare
   "not" is bigram-guarded: inclusive constructions ("not only / not just /
   not merely … X") do NOT count as exclusion cues, so such a mention falls
   through to rule 2 ("ambiguous") instead of masking an over_claim as a
   documented boundary; "does not hold on X" still counts.
2. **Mention without a cue** — the value is named but no exclusion cue is
   nearby (e.g. it sits inside the claim's own scope enumeration, so the
   spec's `widen` disagrees with the claim's text) → ``"ambiguous"``.
3. **Closed enumerated scope** — the value is unmentioned and the text
   declares a closed enumeration *of the value's kind* that omits it →
   ``"declared"``. Enumeration detection is deliberately narrow (see
   `_detect_enumerations`); "of the value's kind" is the kinship test in
   `_has_kinship` (a shared normalized token, or all-numeric vs
   all-numeric). An enumeration without kinship never fires this rule.
   **Caveat (documented trade-off):** a kinship enumeration outranks any
   universal cue in the same text ("consistently … all benchmarks
   (F-MNIST, SVHN, CIFAR-10)" + omitted CIFAR-100 → "declared"). That is
   right when the parenthetical is exhaustive (the usual pattern), but it
   masks an over_claim when the list was merely exemplary ("e.g. …") — v1
   cannot tell the two apart. Distinguishing exhaustive from exemplary
   enumerations needs robust parsing of the Conditions text.
4. **Open/universal scope** — the value is unmentioned, *no* enumeration
   was detected at all, no exclusion cue appears anywhere in the text, and
   a universal scope cue ("all", "across", "every", "consistently", …) is
   present → ``"undeclared"`` (the caught fault).
5. Otherwise → ``"ambiguous"``. Ambiguity is the DEFAULT whenever neither a
   confident declared nor a confident undeclared signal exists; v1 handles
   the phrasings above and abstains elsewhere.

Matching is token-level and therefore word-boundary safe: text and values
are casefolded and split into ``[a-z0-9]+`` runs, so value "C" never
matches inside "except" and "1000" never matches inside "10000". A small
**explicit** alias table normalizes known dataset abbreviations
("ImgN" → "ImageNet", "ObjNet" → "ObjectNet"). There is deliberately no
fuzzy or generic-abbreviation matching: an uncertain name simply fails to
match and the surrounding rules abstain to "ambiguous" rather than
committing a confident wrong class.
"""

from __future__ import annotations

from typing import Literal

WidenClassification = Literal["declared", "undeclared", "ambiguous"]

TokenSeq = tuple[str, ...]

# Token characters: ASCII lowercase letters and digits only, never the wider
# Unicode set `str.isalnum` accepts.
_TOKEN_CHARS: frozenset[str] = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")

# Explicit, append-only abbreviation aliases (table axis label → claim-text
# name), applied token-wise after casefolding. Kept tiny and literal on
# purpose: no prefix/subsequence heuristics (see module docstring).
#
# Known limitation: an unmapped abbreviation token can misclassify
# *membership*. E.g. value "ImgN-S" vs claim text "(ImageNet-Sketch, …)" —
# with no "s" ↔ "sketch" entry the membership check fails, so the kinship
# enumeration fires "declared" (omitted) even though the value IS a member.
# The fix is extending this map with the corpus's abbreviation, never fuzzy
# matching (a fuzzy matcher could commit a confident wrong class; a stale
# map only mislabels the honest-boundary direction and is auditable here).
_ALIASES: dict[str, str] = {
    "imgn": "imagenet",
    "objnet": "objectnet",
}

# Followers that turn a bare "not" into an *inclusive* construction ("not
# only X but also Y") rather than an exclusion; see `_is_exclusion_cue_at`.
_INCLUSIVE_NOT_FOLLOWERS: frozenset[str] = frozenset({"only", "just", "merely"})

# Cue tokens that mark a nearby value mention as an explicit exclusion
# ("… except X", "excluding X", "does not hold on X", "X is excluded", …).
_EXCLUSION_CUES: frozenset[str] = frozenset(
    {
        "except",
        "excepting",
        "excluding",
        "excluded",
        "excludes",
        "not",
        "without",
        "outside",
        "omitting",
        "omitted",
        "omits",
        "beyond",
    }
)

# Cue tokens that mark open/universal scope phrasing ("across OOD datasets",
# "on all datasets", "consistently improves", …).
_UNIVERSAL_CUES: frozenset[str] = frozenset(
    {"all", "every", "any", "always", "consistently", "universally", "across"}
)

_CUE_WINDOW_BEFORE: int = 5
_CUE_WINDOW_AFTER: int = 3

# Closed-enumeration surface forms (deliberately narrow — see
# `_detect_enumerations`). Each yields the raw comma-carrying list text.
_COLON_LIST_STOPS: frozenset[str] = frozenset(".;:{}()\n")
_INLINE_LIST_STOPS: frozenset[str] = frozenset(".;:(){}")
_INLINE_LIST_TAIL_STOPS: frozenset[str] = _INLINE_LIST_STOPS | {","}
_INLINE_LIST_CUES: tuple[str, ...] = ("on", "across", "over", "among", "in", "for")

# Case-insensitive matching of the ASCII cue words follows Unicode simple case
# folding, which pairs `i` with U+0130 and U+0131 and `s` with U+017F as well as
# with the uppercase letter.
_CASELESS_EXTRAS: dict[str, str] = {"i": "\u0130\u0131", "s": "\u017f"}


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _caseless_word_at(text: str, start: int, word: str) -> bool:
    """`word` (lowercase ASCII) at `start`, compared case-insensitively."""

    if start + len(word) > len(text):
        return False
    return all(
        ch in (letter, letter.upper()) or ch in _CASELESS_EXTRAS.get(letter, "")
        for ch, letter in zip(text[start : start + len(word)], word, strict=True)
    )


def _whole_word_at(text: str, start: int, word: str) -> bool:
    """`word` at `start`, case-insensitively, with no word character on either side."""

    end = start + len(word)
    return (
        _caseless_word_at(text, start, word)
        and (start == 0 or not _is_word_char(text[start - 1]))
        and (end == len(text) or not _is_word_char(text[end]))
    )


def _skip_space(text: str, start: int) -> int:
    index = start
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _run_end(text: str, start: int, stops: frozenset[str]) -> int:
    """Index of the first character at or after `start` that is in `stops`."""

    index = start
    while index < len(text) and text[index] not in stops:
        index += 1
    return index


def _bracketed_lists(text: str, open_: str, close: str) -> list[str]:
    """Contents of innermost `open_ ... close` pairs that contain a comma.

    The content holds neither bracket, so an outer pair around a nested one
    never matches; only the innermost pair can.
    """

    lists: list[str] = []
    brackets = frozenset((open_, close))
    for start, ch in enumerate(text):
        if ch != open_:
            continue
        end = _run_end(text, start + 1, brackets)
        if end < len(text) and text[end] == close and "," in text[start + 1 : end]:
            lists.append(text[start + 1 : end])
    return lists


def _colon_lists(text: str) -> list[str]:
    """Comma lists introduced by a colon: `Scope: A, B, C`.

    After the colon and any whitespace (newlines included), the list runs to
    the next `.`, `;`, `:`, brace, parenthesis, or newline, and must contain a
    comma.
    """

    lists: list[str] = []
    for index, ch in enumerate(text):
        if ch != ":":
            continue
        start = _skip_space(text, index + 1)
        candidate = text[start : _run_end(text, start, _COLON_LIST_STOPS)]
        if "," in candidate:
            lists.append(candidate)
    return lists


def _inline_list_end(text: str, start: int) -> int | None:
    """End of a `A, B, and C` list body that begins at `start`, else `None`.

    The body stays inside one run free of `.`, `;`, `:`, parentheses, and
    braces. It needs a comma after at least one character, then the first
    whole word "and" after that comma, then a tail of at least one character
    that runs to the next comma or stop character.
    """

    run_end = _run_end(text, start, _INLINE_LIST_STOPS)
    comma = text.find(",", start + 1, run_end)
    if comma == -1:
        return None
    for word_start in range(comma + 1, run_end - 2):
        tail = word_start + 3
        if (
            _whole_word_at(text, word_start, "and")
            and tail < len(text)
            and text[tail] not in _INLINE_LIST_TAIL_STOPS
        ):
            return _run_end(text, tail, _INLINE_LIST_TAIL_STOPS)
    return None


def _inline_list_at(text: str, start: int) -> tuple[str, int] | None:
    """A preposition-led inline list at `start`, as `(list text, end)`.

    `start` holds a whole-word cue ("on", "across", "over", "among", "in",
    "for"; case-insensitive) followed by whitespace. The list body may begin
    anywhere after the first whitespace character; the latest start that
    yields a body wins, so leading whitespace stays out of the list when it can.
    """

    if start > 0 and _is_word_char(text[start - 1]):
        return None
    for cue in _INLINE_LIST_CUES:
        if not _caseless_word_at(text, start, cue):
            continue
        space_start = start + len(cue)
        space_end = _skip_space(text, space_start)
        for body_start in range(space_end, space_start, -1):
            end = _inline_list_end(text, body_start)
            if end is not None:
                return text[body_start:end], end
    return None


def _inline_lists(text: str) -> list[str]:
    """Non-overlapping preposition-led inline lists, scanned left to right."""

    lists: list[str] = []
    index = 0
    while index < len(text):
        found = _inline_list_at(text, index)
        if found is None:
            index += 1
            continue
        list_text, index = found
        lists.append(list_text)
    return lists


def _split_items(text: str) -> list[str]:
    """Split a list on `,` and on the whole words "and" and "or" (any case)."""

    parts: list[str] = []
    part_start = 0
    index = 0
    while index < len(text):
        width = 0
        if text[index] == ",":
            width = 1
        elif _whole_word_at(text, index, "and"):
            width = 3
        elif _whole_word_at(text, index, "or"):
            width = 2
        if width:
            parts.append(text[part_start:index])
            index += width
            part_start = index
        else:
            index += 1
    parts.append(text[part_start:])
    return parts


def _ascii_token_runs(text: str) -> list[str]:
    """Maximal runs of `_TOKEN_CHARS` in `text`."""

    runs: list[str] = []
    current: list[str] = []
    for ch in text:
        if ch in _TOKEN_CHARS:
            current.append(ch)
        elif current:
            runs.append("".join(current))
            current = []
    if current:
        runs.append("".join(current))
    return runs


def _tokenize(text: str) -> TokenSeq:
    """Casefold, split into ``[a-z0-9]+`` runs, and apply the alias table.

    Token-level matching is what makes every comparison word-boundary safe;
    the alias table maps known abbreviations onto their claim-text names so
    e.g. axis value "ImgN-v2" and claim text "ImageNet-v2" both normalize
    to ``("imagenet", "v2")``.
    """

    return tuple(_ALIASES.get(token, token) for token in _ascii_token_runs(text.casefold()))


def _find_mentions(text_tokens: TokenSeq, value_tokens: TokenSeq) -> list[int]:
    """Start indices where `value_tokens` occurs contiguously in `text_tokens`."""

    width = len(value_tokens)
    if width == 0:
        return []
    return [
        start
        for start in range(len(text_tokens) - width + 1)
        if text_tokens[start : start + width] == value_tokens
    ]


def _is_exclusion_cue_at(text_tokens: TokenSeq, index: int) -> bool:
    """True if the token at `index` counts as an exclusion cue.

    Bigram guard on "not": an inclusive continuation ("not only", "not
    just", "not merely") *includes* the following value rather than
    excluding it, so it must not count — otherwise "holds not only on X
    but …" would false-declare X and mask an over_claim as a
    documented_boundary. A bare "not" in any other position still counts
    ("does not hold on X").
    """

    token = text_tokens[index]
    if token not in _EXCLUSION_CUES:
        return False
    if token == "not" and index + 1 < len(text_tokens):
        return text_tokens[index + 1] not in _INCLUSIVE_NOT_FOLLOWERS
    return True


def _mention_has_exclusion_cue(text_tokens: TokenSeq, start: int, width: int) -> bool:
    """True if a valid exclusion cue sits in the window around one mention."""

    window = (
        *range(max(0, start - _CUE_WINDOW_BEFORE), start),
        *range(start + width, min(len(text_tokens), start + width + _CUE_WINDOW_AFTER)),
    )
    return any(_is_exclusion_cue_at(text_tokens, index) for index in window)


def _detect_enumerations(text: str) -> list[tuple[TokenSeq, ...]]:
    """Find closed enumerations in `text`; each is a tuple of item token seqs.

    Fires only on four clear surface patterns, each requiring ≥2 non-empty
    items after splitting on commas / "and" / "or" (conservative:
    enumeration-ish structure outside these patterns is simply not detected,
    and the caller's default is abstention):

    - a parenthesized comma list: ``(A, B, C)``;
    - a braced comma list: ``{A, B, C}`` (e.g. ``k∈{1000,2000}``);
    - a colon-introduced comma list: ``Scope: A, B, C`` (up to the next
      sentence/clause delimiter);
    - a preposition-led inline list ending in "and": ``on A, B, and C``.
    """

    enumerations: list[tuple[TokenSeq, ...]] = []
    candidates = (
        *_bracketed_lists(text, "(", ")"),
        *_bracketed_lists(text, "{", "}"),
        *_colon_lists(text),
        *_inline_lists(text),
    )
    for candidate in candidates:
        items = tuple(tokens for part in _split_items(candidate) if (tokens := _tokenize(part)))
        if len(items) >= 2:
            enumerations.append(items)
    return enumerations


def _has_kinship(value_tokens: TokenSeq, enumeration: tuple[TokenSeq, ...]) -> bool:
    """True if `enumeration` plausibly enumerates the value's kind.

    Kinship = some item shares ≥1 normalized token with the value (e.g.
    "ImgN-v2" shares "imagenet" with "ImageNet-S"), or the value and every
    item are purely numeric (e.g. widen "5000" vs ``{1000, 2000}``). An
    enumeration without kinship (say a metrics list ``(R²>0.7, PEA>0.7)``
    against a dataset value) never counts as a closed scope for the value.
    """

    value_set = set(value_tokens)
    if any(value_set & set(item) for item in enumeration):
        return True
    all_numeric = all(token.isdigit() for token in value_tokens) and all(
        token.isdigit() for item in enumeration for token in item
    )
    return all_numeric


def widen_ground(statement: str | None, conditions: str | None) -> str:
    """The claim text a widened value is classified against: conditions, else the statement."""

    if conditions is not None:
        return conditions
    return statement if statement is not None else ""


def classify_widen_text(ground: str, value: str) -> WidenClassification:
    """Classify a flipping `widen` value against the claim's ground text.

    Implements the five-step decision rule documented in the module
    docstring over `ground`, the claim's conditions or, without them, its
    statement (`widen_ground`). Pure and deterministic; conservative by
    construction — "ambiguous" is the default outcome.
    """

    value_tokens = _tokenize(value)
    if not value_tokens:
        return "ambiguous"
    text_tokens = _tokenize(ground)

    mentions = _find_mentions(text_tokens, value_tokens)
    if mentions:
        if any(
            _mention_has_exclusion_cue(text_tokens, start, len(value_tokens)) for start in mentions
        ):
            return "declared"  # rule 1: explicit exclusion
        return "ambiguous"  # rule 2: mentioned, but its role is unclear

    enumerations = _detect_enumerations(ground)
    if any(_has_kinship(value_tokens, enum) for enum in enumerations):
        # rule 3: a closed enumeration of the value's kind omits the value
        # (membership would have surfaced as a mention above).
        return "declared"
    if enumerations:
        return "ambiguous"  # enumeration present but not confidently about this value
    if any(_is_exclusion_cue_at(text_tokens, index) for index in range(len(text_tokens))):
        return "ambiguous"  # an unparsed exclusion hedge blocks a confident over_claim
    if any(token in _UNIVERSAL_CUES for token in text_tokens):
        return "undeclared"  # rule 4: open/universal scope, value nowhere declared
    return "ambiguous"  # rule 5: default abstention
