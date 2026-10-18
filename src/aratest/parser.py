"""Parse `logic/claims.md` text into typed `Claim` records.

The format (per ara-schema.md). `Falsification criteria` is the ARA format's
frozen field name; it states when the claim is violated.

    ## C{NN}{sep} {title}       # {sep}: `-`, `:`, en dash, or em dash
    - **Statement**: ...
    - **Conditions**: ...
    - **Status**: hypothesis | supported | refuted
    - **Falsification criteria**: ...
    - **Proof**: [E01, E02]
    - **Evidence basis**: ...
    - **Dependencies**: [C01]    # optional content; bullet still present
    - **Tags**: a, b, c

We accept minor formatting drift the upstream Compiler is known to emit:
- `**Falsification**` as a shorthand for `**Falsification criteria**`,
- `Dependencies: none` / `Dependencies: —` / `Dependencies: n/a` as empty,
- bracketed OR comma-separated lists for proof/dependencies/tags,
- the `**Conditions**` and `**Evidence basis**` bullets may be omitted
  entirely: ARAs compiled before the eight-field schema revision ship
  six-field claims. A claim missing
  either bullet still parses; `Claim.conditions` / `.evidence_basis` is
  `None` in that case. If the bullet IS present, it must still be
  non-empty — that remains a parse error, enforced by `schema.Claim`.

We also accept the **research-manager dialect**, which a `claims.md` grown
by the ARA research-manager skill writes on top of the Compiler's vocabulary:
- a `**Sources**` bullet, into `Claim.sources`;
- the annotation bullets `**Last revised**`, `**From staging**`,
  `**Crystallized via**`, `**Taste**` and `**Note**`, into
  `Claim.extensions` under their normalized labels;
- a `(qualifier)` between the bold label and the colon — `**Taste** (optional):`
  is what the skill writes;
- a markdown SUB-LIST under a list-valued bullet, which is then the list;
- HTML comments, blanked with the fenced-code blocks before any scanning.

The dialect vocabulary is a second ALLOW-LIST, not an escape hatch: a bullet
whose label is in neither list still raises. That is what keeps an unmodeled
field visible instead of silently swept into `extensions`.

Everything else surfaces as a parse error — we do not silently coerce.
In particular:
- unindented prose lines inside a claim block (after a blank line) are
  rejected, not glued onto the previous bullet's value;
- duplicate field bullets within one claim are rejected;
- duplicate claim ids across the document are rejected;
- malformed bracketed list syntax (unbalanced `[` / `]`) is rejected;
- heading content the parser cannot account for as a claim header is
  rejected: a document with headings but zero recognized claim headers,
  or a claim-shaped heading (an h2..h6 line whose text starts with `C`
  followed by a digit) that no claim header match covers, raises rather
  than silently dropping the claim;
- `##` headers inside fenced code blocks are skipped so that quoting the
  schema's own examples does not produce phantom claims.
"""

from __future__ import annotations

from ._id_shape import claim_heading_id, decimal_run_end, is_experiment_id
from .schema import Claim

# Balanced delimiters `_split_top_level` refuses to split inside. Guillemets are
# here because the dialect's `Sources` entries quote source text with them.
_NESTING_OPEN: dict[str, str] = {"(": ")", "[": "]", "«": "»"}
_NESTING_CLOSE: dict[str, str] = {close: open_ for open_, close in _NESTING_OPEN.items()}

# Claim headers are recognized by `claim_heading_id`: `## C{NN}{sep} title`,
# where only spaces and tabs separate the parts. Line-local matching is
# load-bearing. Were a newline allowed between the id and the separator,
# `## C01` followed by `- **Statement**: x` would read as ONE header, consuming
# the Statement bullet as the title, and the claim would then fail with
# `ValidationError: statement Field required`, a loud error naming the wrong
# defect. Kept line-local, `## C01` falls through to the union guard, which
# reports the actual problem.


def _is_any_heading(line: str) -> bool:
    """Any heading line at all (h2..h6).

    No requirement for text after the hashes: a bare `##` line followed by
    `C01: Title` on the next line is also drift, and requiring a non-space
    character would let it return [] silently.
    """

    return line.startswith("##")


def _is_near_miss(line: str) -> bool:
    """A claim-SHAPED heading: h2..h6, optional spaces or tabs, `C`, one digit.

    Deliberately looser than `claim_heading_id`'s two-digit id, so a
    single-digit id is still recognized as claim-shaped drift.

    What tightening this to two digits actually costs: NOT the lone-`## C1: x`
    case — that document has no header matches at all, so Rule 1 catches it
    either way. The loss is a single-digit header sitting ALONGSIDE a valid
    claim: it stops being claim-shaped, falls through into the previous claim's
    body, and surfaces as `C01: unindented prose inside claim block` — a loud
    error blaming the wrong claim. Pinned by
    test_single_digit_near_miss_beside_a_valid_claim_names_itself.
    """

    level = len(line) - len(line.lstrip("#"))
    if not 2 <= level <= 6:
        return False
    rest = line[level:].lstrip(" \t")
    return rest.startswith("C") and decimal_run_end(rest, 1) > 1


def _match_bullet(line: str) -> tuple[str, str] | None:
    """`(label, value)` of a `- **Label**: value` field bullet, else `None`.

    The label runs to the first `*` and must be closed by `**`. A parenthetical
    qualifier may sit between the bold label and the colon: the research-manager
    skill writes `- **Taste** (optional):`, which without this matched no bullet
    at all and was silently glued onto the previous field's value as a
    continuation line. The qualifier is discarded: it annotates the bullet, it
    is not part of the label. The value is the text after the colon, without
    its leading spaces and tabs.
    """

    if not line.startswith("-"):
        return None
    after_dash = line[1:].lstrip()
    if len(after_dash) == len(line) - 1 or not after_dash.startswith("**"):
        return None
    label, star, rest = after_dash[2:].partition("*")
    if not label or not star or not rest.startswith("*"):
        return None
    rest = rest[1:].lstrip(" \t")
    if rest.startswith("("):
        _, close, after_qualifier = rest.partition(")")
        after_qualifier = after_qualifier.lstrip(" \t")
        if close and after_qualifier.startswith(":"):
            return label, after_qualifier[1:].lstrip(" \t")
        return None
    if rest.startswith(":"):
        return label, rest[1:].lstrip(" \t")
    return None


def _sub_bullet_text(line: str) -> str | None:
    """Text of an indented markdown list item directly under a bullet, else `None`.

    Captured ALONGSIDE the joined continuation buffer, never instead of it, so a
    field that does not consume sub-items keeps exactly the value it would have
    without sub-list support.
    """

    body = line.lstrip(" \t")
    if len(body) == len(line) or not body.startswith("-"):
        return None
    text = body[1:].lstrip()
    if len(text) == len(body) - 1:
        return None
    return text


def _opens_fence(line: str) -> tuple[str, int] | None:
    """The `(character, run length)` of the code fence `line` opens, else `None`.

    A CommonMark fence is a run of three or more backticks or tildes. A
    backtick fence's info string may not contain a backtick, so a line such
    as ```` ```x``` ```` is inline code, not a fence.
    """

    stripped = line.lstrip()
    char = stripped[:1]
    if char not in {"`", "~"}:
        return None
    rest = stripped.lstrip(char)
    length = len(stripped) - len(rest)
    if length < 3 or (char == "`" and "`" in rest):
        return None
    return char, length


def _closes_fence(line: str, fence: tuple[str, int]) -> bool:
    """Whether `line` closes `fence`: only its character, at least as many times."""

    char, length = fence
    stripped = line.strip()
    return len(stripped) >= length and stripped == char * len(stripped)


def _opens_comment(line: str) -> bool:
    return line.lstrip().startswith("<!--")


def _closes_comment(line: str) -> bool:
    return line.rstrip().endswith("-->")


_FIELD_ALIASES: dict[str, str] = {
    "statement": "statement",
    "conditions": "conditions",
    "status": "status",
    # frozen on-disk value; means violated: the ARA field and its short form.
    "falsification criteria": "falsification_criteria",
    "falsification": "falsification_criteria",
    "proof": "proof",
    "sources": "sources",
    "evidence basis": "evidence_basis",
    "provenance": "provenance",
    "dependencies": "dependencies",
    "tags": "tags",
}

# The research-manager dialect's annotation bullets. A CLOSED vocabulary,
# collected into `Claim.extensions` under these labels. Deliberately not open:
# an ad-hoc label (for example `**re-tag (2026-08-18)**`)
# must still raise, or `extensions` becomes the silent-drop the allow-list
# exists to prevent.
_EXTENSION_LABELS: frozenset[str] = frozenset(
    {"last revised", "from staging", "crystallized via", "taste", "note"}
)
# Routing sentinel, not a `Claim` field name: `_parse_block` maps every
# extension label to this and keys the value by its LABEL, so two different
# annotation bullets do not collide as one "duplicate field".
_EXTENSION_KEY: str = "\x00extension"

_LIST_FIELDS: frozenset[str] = frozenset({"proof", "dependencies", "tags"})
# Compiler-emitted sentinels for "no entries". `-` (a lone ASCII hyphen) is
# deliberately NOT here — a single hyphen inside a list bullet is more likely
# to be a malformed list than an intentional "empty" marker.
_EMPTY_TOKENS: frozenset[str] = frozenset({"none", "—", "n/a", "na", ""})


def _strip_non_content(text: str) -> str:
    """Replace fenced code blocks and HTML comments with blank lines.

    Preserves line numbers (so error messages still line up) but ensures
    that `## C{NN}:` examples quoted inside a ``` or ~~~ fence — or inside an
    `<!-- ... -->` comment — are not picked up as claim headers. A fence
    closes only on a bare run of its own character at least as long as the
    one that opened it, so a ~~~ line quoted inside a ``` block stays code.

    HTML comments are blanked here rather than skipped in `_parse_block`
    because a comment is markdown structure at every level: a claim can carry
    one between its header and its first bullet, where the block parser could
    only have reported it as stray prose. Blanking is
    line-oriented — a comment that opens and closes mid-line takes the whole
    line with it, which is what the skill writes and all we need to model.
    """

    out: list[str] = []
    fence: tuple[str, int] | None = None
    in_comment = False
    for line in text.splitlines():
        if in_comment:
            out.append("")
            if _closes_comment(line):
                in_comment = False
            continue
        if fence is not None:
            out.append("")
            if _closes_fence(line, fence):
                fence = None
            continue
        fence = _opens_fence(line)
        if fence is not None:
            out.append("")
            continue
        if _opens_comment(line):
            out.append("")
            in_comment = not _closes_comment(line)
            continue
        out.append(line)
    trailing_newline = "\n" if text.endswith("\n") else ""
    return "\n".join(out) + trailing_newline


def _split_top_level(s: str, sep: str) -> list[str]:
    """Split `s` on `sep`, ignoring separators nested inside a bracket pair.

    Nesting is `(...)`, `[...]` and `«...»` — balanced delimiters, not the
    citation grammar. Needed because in the research-manager dialect NEITHER
    candidate separator is safe naively: an inline `Proof` value can put a `,`
    inside a parenthetical, and an inline `Sources` value a `;` inside a
    `«quote»`. An unclosed delimiter simply
    never lowers the depth again, so the tail stays one token rather than
    splitting somewhere arbitrary.
    """

    out: list[str] = []
    buf: list[str] = []
    stack: list[str] = []
    for ch in s:
        if ch in _NESTING_OPEN:
            stack.append(ch)
        elif ch in _NESTING_CLOSE:
            if stack and stack[-1] == _NESTING_CLOSE[ch]:
                stack.pop()
        elif ch == sep and not stack:
            out.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    out.append("".join(buf).strip())
    return [tok for tok in out if tok]


def _brackets_balanced(s: str) -> bool:
    """Every `[` in `s` closes, in order. Guillemets and parentheses are NOT
    checked: prose inside a pointer may open one and never close it, and that
    is not a list-syntax defect."""

    depth = 0
    for ch in s:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _split_pointers(s: str) -> list[str]:
    """Entries of a `Proof` bullet that is not a plain `E{NN}` list.

    Order matters. A comma split whose every token is an `E{NN}` id is the
    Compiler form and is returned unchanged, so nothing about a Compiler-written
    artifact — including a `[E01, X99]` typo, which still splits into two and is
    still reported downstream — moves. Only a value that is NOT that form is
    treated as pointers, and then the dialect's dominant separator is `;` when
    one occurs at top level, `,` otherwise.
    """

    commas = _split_top_level(s, ",")
    if commas and all(is_experiment_id(tok) for tok in commas):
        return commas
    semicolons = _split_top_level(s, ";")
    return semicolons if len(semicolons) > 1 else commas


def _split_list(claim_id: str, field: str, raw: str) -> list[str]:
    s = raw.strip()
    has_open = s.startswith("[")
    has_close = s.endswith("]")
    if has_open ^ has_close:
        raise ValueError(
            f"{claim_id}: malformed list syntax for {field!r}: unbalanced brackets in {raw!r}"
        )
    if has_open and has_close:
        s = s[1:-1]
    # `proof` is exempt from the stray-bracket rejection: a dialect pointer
    # legitimately carries a balanced inner `[...]`. It is held to BALANCE
    # instead, which still rejects everything the stray check was aimed at.
    if field == "proof":
        if not _brackets_balanced(s):
            raise ValueError(
                f"{claim_id}: malformed list syntax for {field!r}: unbalanced brackets in {raw!r}"
            )
    elif "[" in s or "]" in s:
        raise ValueError(
            f"{claim_id}: malformed list syntax for {field!r}: stray bracket in {raw!r}"
        )
    if s.lower() in _EMPTY_TOKENS:
        return []
    if field == "proof":
        return _split_pointers(s)
    return [tok.strip() for tok in s.split(",") if tok.strip()]


def _unwrap_code_span(entry: str) -> str:
    """Strip one pair of enclosing backticks. The skill wraps every `Sources`
    sub-item in a code span; the backticks are its markdown, not the citation."""

    s = entry.strip()
    if len(s) >= 2 and s.startswith("`") and s.endswith("`"):
        return s[1:-1].strip()
    return s


def _split_sources(raw: str, subs: list[str]) -> list[str]:
    """`Sources` entries, split on MARKDOWN STRUCTURE ONLY.

    Two forms are in the wild, often in one file: a sub-list under an empty
    bullet, and a bracketed inline value whose entries are separated by `;`.
    The sub-list form delimits itself. The inline form is split at TOP LEVEL
    only — a value can put a `;` inside an entry's `«quote»`, and a naive split
    would cut that entry in half.

    This deliberately does not parse the `value ← ref «quote» [role]` citation
    grammar. That grammar belongs to the research-manager skill and is not in
    `ara-schema.md`; modeling it here would bind the released library to a
    format it does not own. We split on markdown and on balanced delimiters;
    we do not interpret.
    """

    if subs:
        return [item for item in map(_unwrap_code_span, subs) if item]
    s = raw.strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1].strip()
    if s.lower() in _EMPTY_TOKENS:
        return []
    return [_unwrap_code_span(entry) for entry in _split_top_level(s, ";")]


def _parse_block(claim_id: str, body: str) -> Claim:
    fields: dict[str, str | list[str] | dict[str, str]] = {"id": claim_id}
    extensions: dict[str, str] = {}
    current_key: str | None = None
    current_label: str | None = None
    current_buf: list[str] = []
    current_subs: list[str] = []
    blank_since_last_bullet = False

    def flush() -> None:
        if current_key is None:
            return
        raw_value = " ".join(part.strip() for part in current_buf).strip()
        if current_key == _EXTENSION_KEY:
            assert current_label is not None
            if current_label in extensions:
                raise ValueError(f"{claim_id}: duplicate field {current_label!r}")
            extensions[current_label] = raw_value
            return
        if current_key in fields:
            raise ValueError(f"{claim_id}: duplicate field {current_key!r}")
        if current_key == "sources":
            fields[current_key] = _split_sources(raw_value, current_subs)
        elif current_key in _LIST_FIELDS:
            # A markdown sub-list under a list-valued bullet IS the list, and
            # its items are taken verbatim: they already delimit themselves, so
            # comma-splitting them would shred an item that contains a comma.
            fields[current_key] = (
                [_unwrap_code_span(item) for item in current_subs]
                if current_subs
                else _split_list(claim_id, current_key, raw_value)
            )
        else:
            fields[current_key] = raw_value

    for line in body.splitlines():
        bullet = _match_bullet(line)
        if bullet is not None:
            flush()
            raw_label, value = bullet
            label = raw_label.strip().lower()
            mapped = _FIELD_ALIASES.get(label)
            if mapped is None and label in _EXTENSION_LABELS:
                mapped = _EXTENSION_KEY
            if mapped is None:
                raise ValueError(f"{claim_id}: unknown field {raw_label!r}")
            current_key = mapped
            current_label = label
            current_buf = [value]
            current_subs = []
            blank_since_last_bullet = False
            continue

        if not line.strip():
            blank_since_last_bullet = True
            continue

        if current_key is None:
            # Stray non-bullet content before the first bullet — Compiler
            # never emits this; reject loudly.
            raise ValueError(f"{claim_id}: unexpected non-bullet line before first field: {line!r}")

        # A continuation line is only acceptable if (a) no blank line has
        # been seen since the last bullet (CommonMark loose-list wrap), or
        # (b) it is indented (explicit continuation). Otherwise it is stray
        # prose and must not be silently glued to the previous field.
        is_indented = line.startswith((" ", "\t"))
        if blank_since_last_bullet and not is_indented:
            raise ValueError(
                f"{claim_id}: unindented prose inside claim block "
                f"(not a bullet, not a continuation): {line!r}"
            )
        # Sub-list bookkeeping runs ALONGSIDE the buffer, never instead of it:
        # `current_buf` still receives every continuation line, so a field that
        # ignores `current_subs` sees exactly the value it would without sub-lists.
        sub = _sub_bullet_text(line)
        if sub is not None:
            current_subs.append(sub.strip())
        elif current_subs:
            current_subs[-1] = f"{current_subs[-1]} {line.strip()}".strip()
        current_buf.append(line.strip())

    flush()
    if extensions:
        fields["extensions"] = extensions
    return Claim.model_validate(fields)


def parse_claims_md(text: str) -> list[Claim]:
    """Parse a `claims.md` document into a list of validated Claim records.

    Raises `ValueError` on any structural problem (unknown field, missing
    field, malformed id, duplicate field, duplicate claim id, malformed
    list, stray prose, unrecognized heading content) and propagates
    `pydantic.ValidationError` for field-level violations (bad regex, bad
    status, etc.). Returns claims in document order.

    An empty list means the document is legitimately claim-free (no
    headings at all); it never means "headers were present but drifted".
    """

    # parse_claims_md(text)
    #   |
    #   v
    # _strip_non_content          ## inside ``` or <!-- --> becomes a blank line
    #   |
    #   v
    # headers = lines claim_heading_id recognizes
    #   |
    #   +-- headers empty?
    #   |     |
    #   |     |-- yes --> any h2..h6 line?
    #   |     |             |-- yes --> raise  "no recognized claim headers,
    #   |     |             |            but the document has heading content"
    #   |     |             `-- no  --> return []   legitimately claim-free
    #   |     |                          (`# Claims` only, or empty document)
    #   |     `-- no  --> continue
    #   v
    # every claim-shaped line (`_is_near_miss`) a header?
    #   |                        ONE digit, on purpose
    #   |-- no  --> raise "unrecognized claim heading: '...'"
    #   `-- yes --> _parse_block each --> list[Claim]
    #
    # Both rules run AFTER _strip_non_content, so `##` inside a fenced code
    # block cannot trigger either one.
    scanned = _strip_non_content(text)
    # `_strip_non_content` rejoins lines with `\n` only, so splitting on it
    # gives the same lines. `starts[i]` is the offset of line `i`; one extra
    # entry past the end lets a body slice run to the end of `scanned`.
    lines = scanned.split("\n")
    starts: list[int] = []
    offset = 0
    for line in lines:
        starts.append(offset)
        offset += len(line) + 1
    starts.append(len(scanned))
    headers: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        claim_id = claim_heading_id(line)
        if claim_id is not None:
            headers.append((index, claim_id))
    header_lines = {index for index, _ in headers}

    # Rule 1 — wholesale drift: nothing recognized, but there IS heading content.
    if not headers:
        stray = next((line for line in lines if _is_any_heading(line)), None)
        if stray is not None:
            raise ValueError(
                f"no recognized claim headers, but the document has heading "
                f"content; first heading: {stray!r}"
            )
        return []

    # Rule 2 — partial drift: a claim-shaped heading that did not parse.
    # Runs BEFORE the per-block loop, so the error names the offending header
    # instead of misattributing it to the preceding claim (a malformed header
    # in the middle of a document otherwise leaks into the previous claim's
    # body and surfaces as "C01: unindented prose inside claim block" or
    # "C01: duplicate field 'statement'" — both blaming the wrong claim).
    # The message text predates the move off regular expressions and is kept
    # unchanged.
    for index, line in enumerate(lines):
        if index not in header_lines and _is_near_miss(line):
            raise ValueError(
                f"unrecognized claim heading (not matched by _CLAIM_HEADER_RE): {line!r}"
            )

    claims: list[Claim] = []
    seen_ids: set[str] = set()
    for position, (index, claim_id) in enumerate(headers):
        if claim_id in seen_ids:
            raise ValueError(f"duplicate claim id {claim_id!r}")
        seen_ids.add(claim_id)
        # The body runs from the line after the header to the next header line.
        next_header = headers[position + 1][0] if position + 1 < len(headers) else len(lines)
        body = scanned[starts[index + 1] : starts[next_header]]
        claims.append(_parse_block(claim_id, body))
    return claims
