# The claims file

aratest reads the claims of an ARA from `logic/claims.md`. Every claim that
[`aratest/spec.yaml`](spec-file.md) declares must exist there, and every claim
there that the spec does not declare is listed as undeclared.

The parser accepts the claim format the ARA Compiler writes, plus the extra
bullets that the research-manager skill adds. Both are skills of the
[ARA project](https://github.com/ARA-Labs/Agent-Native-Research-Artifact)
that write `logic/claims.md`: the Compiler builds an ARA from a paper or
repository, and the research-manager records a research session into one.
The parser does not guess. A file it
cannot read fully is an error, so a typo never silently drops a claim or a field.

## A claim

```markdown
# Claims

## C01: Pruning keeps accuracy
- **Statement**: Pruning 50% of the weights lowers top-1 accuracy by less than 1 point.
- **Conditions**: ResNet-50 on ImageNet; one training seed.
- **Status**: supported
- **Falsification criteria**: A 50%-pruned model loses 1 point or more of top-1 accuracy.
- **Proof**: [E01, E02]
- **Evidence basis**: Table 2.
- **Dependencies**: none
- **Tags**: pruning, accuracy
```

Each claim is a `##` header followed by field bullets. Separate claims with a
blank line.

## Claim headers

A claim header is `##`, the claim ID, a separator, and a title, all on one line:

- The ID is `C` followed by two or more digits: `C01`, `C12`, `C123`.
- The separator is a colon, a hyphen, an en dash, or an em dash. Spaces around it
  are optional: `## C01: Title`, `## C01 - Title`, and `## C01—Title` all parse.
- Only level-2 headings are claim headers.

Anything before the first claim header (a `# Claims` title, an overview section,
prose) is ignored. After the first claim header, every line up to the next claim
header belongs to that claim.

| Header | Result |
|---|---|
| `## C01: Title` | Claim `C01` |
| `## C001 – Title` | Claim `C001` |
| `### C01: Title` | Error: a claim-shaped heading that is not a claim header |
| `## C1: Title` | Error: the ID needs two digits |
| `## C01 Title` | Error: no separator |

A file with no headings of level 2 or deeper has no claims. A file that has such
headings but no claim header is an error, so a file whose headers all drifted is
reported rather than read as empty.

## Fields

Each field is a bullet of the form `- **Label**: value`. Labels are matched
without regard to case, the fields may come in any order, and each field may
appear once.

| Label | Required | Value |
|---|---|---|
| `Statement` | yes | Text. |
| `Conditions` | no | Text. Omit the bullet rather than leave it empty. |
| `Status` | yes | `hypothesis`, `testing`, `supported`, or `refuted`, in lowercase. |
| `Falsification criteria` | yes | Text: when the claim is violated. `Falsification` is accepted as a short form. |
| `Proof` | yes | A list of at least one entry (see [Lists](#lists)). |
| `Evidence basis` | no | Text. Omit the bullet rather than leave it empty. |
| `Dependencies` | no | A list of claim IDs. `none`, `n/a`, `na`, `—`, or nothing means no dependencies. |
| `Tags` | yes | A list of at least one tag. |
| `Provenance` | no | Text, for example `user` or `ai-executed`. |
| `Sources` | no | A list of citations (see [the research-manager dialect](#the-research-manager-dialect)). |

A value may wrap onto following lines. A line directly under the bullet, or an
indented line, continues the value and is joined to it with a space:

```markdown
- **Statement**: Pruning 50% of the weights lowers top-1 accuracy
  by less than 1 point.
```

Only `-` bullets are fields; a `* **Label**:` line is not recognized.

## Lists

`Proof`, `Dependencies`, and `Tags` take a list, written in any of three ways:

```markdown
- **Tags**: [pruning, accuracy]
- **Tags**: pruning, accuracy
- **Tags**:
  - pruning
  - accuracy
```

In the sub-list form each item is one entry, taken as written, so an entry may
contain commas. One pair of backticks around a whole item is removed.

`Proof` entries are usually experiment IDs (`E01`) from `logic/experiments.md`.
They may also be evidence pointers such as file paths. When the inline entries
are not all experiment IDs, they are split on `;` if one occurs, and on `,`
otherwise. A separator inside `(...)`, `[...]`, or `«...»` does not split:

```markdown
- **Proof**: docs/a.md §2 (Table 1, row 3); docs/b.md
```

gives the two entries `docs/a.md §2 (Table 1, row 3)` and `docs/b.md`. The
parsed claim's `experiment_ids` holds only the `E{NN}` entries of `Proof`.

## The research-manager dialect

A claims file grown by the ARA research-manager skill uses a few more forms.
aratest reads them all:

```markdown
## C02 — Pruning speeds up inference
<!-- Recorded by the research-manager skill. -->
- **Statement**: The pruned model runs at least 1.5x faster.
- **Status**: testing
- **Falsification**: The pruned model is less than 1.5x faster on the same hardware.
- **Proof**:
  - `evidence/tables/latency.md` (batch size 1, A100)
  - `trace/exploration_tree.yaml#n12`
- **Sources**:
  - `1.7x ← evidence/tables/latency.md:8 «1.7×» [result]`
- **Provenance**: ai-executed
- **Dependencies**: [C01]
- **Tags**: [pruning, latency]
- **Last revised**: 2026-08-25
- **Taste** (optional):
  - `endorse` on `claim`: approved.
```

- **`Sources`** holds one citation per entry, as a sub-list or as an inline
  `[a; b]` list split on `;`. A `;` inside a `«quote»` does not split. Entries
  are kept verbatim; aratest does not interpret the citation.
- **Annotation bullets** `Last revised`, `From staging`, `Crystallized via`,
  `Taste`, and `Note` are collected into the claim's `extensions`, keyed by their
  lowercase label. A sub-list under one becomes part of its text. These five
  labels are the only extra labels accepted; any other label is still an error.
- **A qualifier in parentheses** between the label and the colon, as in
  `- **Taste** (optional):`, is allowed and dropped.
- **`Status: testing`** marks a claim under test.
- **HTML comments** are skipped, including one between a header and its first
  bullet.

The example parses to these dialect fields (the backticks around the first proof
entry stay, since they do not wrap the whole item):

```python
proof == ["`evidence/tables/latency.md` (batch size 1, A100)", "trace/exploration_tree.yaml#n12"]
sources == ["1.7x ← evidence/tables/latency.md:8 «1.7×» [result]"]
extensions == {"last revised": "2026-08-25", "taste": "- `endorse` on `claim`: approved."}
experiment_ids == ()
```

## Ignored content

- Fenced code blocks: a run of three or more backticks or tildes opens a block,
  and only a bare run of the same character, at least as long, closes it. A
  claim header quoted inside a block is not a claim.
- HTML comments that start a line, through the line that ends with `-->`.
- Everything before the first claim header.

## Rejected content

Loading fails on any of the following, with a message naming the claim:

| Problem | Example |
|---|---|
| A label that is not a known field | `- **Mystery**: ?` gives `C01: unknown field 'Mystery'` |
| A field given twice | `Statement` twice, or `Falsification` beside `Falsification criteria` |
| A claim ID used twice | two `## C01:` headers |
| Text between the header and the first bullet | `Intro text.` directly under `## C01: Title` |
| Unindented text after a blank line inside a claim | a closing paragraph, a `---` rule, or a `## Notes` section after the last claim |
| Unbalanced brackets in a list | `- **Proof**: [E01, E02` |
| A missing required field | no `Tags` bullet |
| An empty required list | `- **Proof**: []` or `- **Tags**: none` |
| An empty optional text field | `- **Conditions**:` with no value |
| A status outside the four values | `Supported`, `partially supported` |
| A dependency that is not a claim ID | `- **Dependencies**: [claim one]` |
| A claim-shaped heading that is not a header | `### C02: Title`, `## C2: Title` |

!!! warning "Keep other content out of the claim blocks"
    Put overview sections before the first claim, not after the last one. Do not
    separate claims with `---` rules: after a blank line a rule is rejected, and
    directly under a bullet it is read as a continuation of that bullet's value.

## Check a claims file

`aratest validate` and `aratest test` load the claims file first and stop with
exit code 2 when it does not parse. The problem is reported as `claims_unreadable`:

```console
$ aratest validate my-ara
error: 1 spec problem(s):
- claims_unreadable: logic/claims.md: C01: unknown field 'Mystery'
```

See [the spec file](spec-file.md#loading-errors) for the other loading errors.
