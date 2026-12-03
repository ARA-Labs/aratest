# The spec file

`aratest/spec.yaml` says, for one ARA, how its evidence files become
measurements and which properties test each claim of
[`logic/claims.md`](claims-file.md). It is reviewed data: it holds no code and
never repeats a reported number. aratest reads only format version 7.

## Location

aratest reads `aratest/spec.yaml` inside the ARA directory, and the file must
resolve inside that directory. Without it the ARA declares nothing: `aratest
test` lists every claim as undeclared and exits with code 5, and `aratest
validate` stops with an error.

`aratest validate --spec PATH` and `aratest evidence --spec PATH` read another
file instead, which may live outside the ARA but must exist. In Python, pass
`spec_path` to [`AraArtifact.load`](../reference/ara.md). `aratest test` always
reads the default file. Evidence paths in the spec always resolve inside the ARA.

The file is UTF-8 YAML (JSON is valid YAML). A mapping key repeated at any depth
is an error, never a silent overwrite. The SHA-256 of the spec is part of the
artifact's revision, so editing the spec changes the revision recorded with
every result.

## Top-level shape

```yaml
format_version: 7
evidence:            # one entry per evidence file
  evidence/tables/table2_main.md:
    metric: {name: acc}
    axes: {Method: method, column: dataset}
labels:              # optional: per axis, spelling -> canonical value
  method: {"Ours (full)": Ours}
claims:              # optional: the tested claims
  - claim_id: C01
    properties:
      - kind: consistency
        metric: acc
        treatment: {method: Ours}
        baseline: {method: Base}
        comparator: gt
        over: dataset
        in_scope: [A, B]
```

| Key | Required | Meaning |
|---|---|---|
| `format_version` | yes | The integer `7`. A quoted `"7"` is an error. |
| `evidence` | yes | The [evidence map](#the-evidence-map). It may be `{}`. |
| `labels` | no | [Labels](#labels) that merge spellings. |
| `claims` | no | The [claims and their properties](#claims-and-properties). |

## The evidence map

`evidence` maps ARA-relative paths to entries. A path names a `.md` file
directly under `evidence/tables/`, `evidence/figures/`, or `evidence/results/`,
spelled canonically (no `./`, `..`, or backslashes). The directory sets the
source kind recorded with each number: `table`, `figure`, or `run`.

An entry says what parsing the Markdown cannot recover:

| Field | Meaning |
|---|---|
| `metric` | `{name: acc}` when every cell of the file reports one metric, or `{axis: column}` when each cell's metric is its value on that parsed axis. A metric axis leaves the coordinates and cannot also be renamed. |
| `axes` | Renames parsed axes to canonical axes. Unlisted axes keep their parsed names. Two axes may not get one name. |
| `at` | Constant coordinates added to every measurement of the file, for a grid split across files. Keys may not collide with renamed axes. |
| `layout` | Opt-in [layouts](#layouts) for stacked headers and standalone schema rows. |
| `projections` | [Projections](#projections) that read a number the ordinary cell grammar does not. |
| `qualifications` | [Qualifications](#qualifications) that mark cells approximate from cited source text. |
| `include_counts` | `true` to read `k / n` cells as exact counts for [`reported_count`](numeric-constraints.md). |

### Parsed axes

Each Markdown table in the file is parsed into cells addressed by axes:

- **Key columns.** The shortest leading run of columns whose values are unique
  across the rows. Each becomes an axis named by its header. A descriptive
  column after a unique first column is therefore a data column of labels, not
  a second key.
- **Data columns.** The other columns form one axis named `column`, valued by
  the header. When every data header splits at its last space into the same set
  of suffixes for each prefix (`ImgN-R R²`, `ImgN-R PEA`, `ObjNet R²`,
  `ObjNet PEA`), they form two axes, `group` and `measure`, instead.
- **Sections.** A heading of level 2 or deeper before a table adds a `section`
  axis valued by its text.

A trailing `↑` or `↓` on a header is dropped. The `#` title, the `Source`,
`Caption`, and `Conditions` metadata bullets, and other prose are not cells. A
file may hold several tables. Print the parsed axes and cells of a file with
`aratest evidence`:

```console
$ aratest evidence evidence/tables/table2_main.md
...
          "axes": [
            "Method",
            "column"
          ],
...
```

Each numeric cell then becomes one measurement: its metric comes from
`metric`, its coordinates from the parsed axes after `axes` renames and `at`,
and both are mapped through `labels`. Two measurements with the same metric and
coordinates in one file are an error. For this file:

```markdown
# Table 3: Accuracy and F1

## Dataset A

| Method | Acc | F1 ↑ |
|---|---|---|
| Ours | 81.2 | 0.79 |
| Base | 78.4 | 0.75 |

## Dataset B

| Method | Acc | F1 ↑ |
|---|---|---|
| Ours | 76.9 | 0.71 |
| Base | 74.0 | 0.70 |
```

this entry gives eight measurements, such as `f1` at
`{method: Ours, dataset: A}` = 0.79:

```yaml
evidence:
  evidence/tables/metrics.md:
    metric: {axis: column}
    axes: {Method: method, section: dataset}
labels:
  dataset: {Dataset A: A, Dataset B: B}
  metric: {Acc: acc, F1: f1}
```

### Cell values

| Cell | Read as |
|---|---|
| `0.903`, `42`, `1.2e-3`, `−1.5` | The number. The Unicode minus is read as `-`. |
| `**79.7**`, `*79.7*` | The number; emphasis is dropped. |
| `93.2%`, `93.2 ± 0.5%` | `93.2`, not divided by 100. The measurement has `percent: true`, and a relation does not compare it with a number printed without a percent sign: that pair is inconclusive. |
| `32,185` | `32185`; a comma before exactly three digits is a thousands separator. `0,123` and `1234,567` are labels. |
| `76.9 ± 2.5` | `76.9`, with a reported spread of `2.5`. |
| `89.98 (68.53%)` | `89.98`; the parenthetical is kept only in the raw text. |
| `957 (approx.)` | The number, marked approximate. Other words that do this are `about`, `around`, `ca.`, `circa`, `est.`, `estimate`, `estimated`, `roughly`, and the longer forms of `approximate`. |
| `63.4 ↑2.3` | `63.4`; a trailing change annotation is dropped. |
| `1935*` | `1935`; one trailing footnote asterisk is dropped. |
| `≈957`, `~0.05` | The number, marked approximate. |
| `12 / 40` | An exact count, read only with `include_counts: true`. |
| `24.8 / 20.0` under a header ending in `Best / Average` | A best/average pair; no measurement. |
| `—`, `–`, `-`, empty | Missing; no measurement. |
| `1-3`, `1,2,3`, `224 x 224 x 3`, `up to 4.7×`, `` `0.75` `` | A label; no measurement unless a projection reads it. |

A measurement's `precision` is the quantum it is printed to: `0.1` for `81.2`,
`0.0001` for `1.2e-3`, `1` for `42`. Relations use it as the noise floor, and a
relation never asserts an approximate number. Cells that contain a digit but
give no number are counted per file in `skipped_cells` of `aratest validate`.

### Layouts

`layout.stacked_headers` reads tables whose consecutive header rows jointly name
each column. Name the first header cell exactly, then each further header row in
order by its first cell; the data rows' first column becomes `row_axis`.

```markdown
| Language Model | Model A | Model A | Model B | Model B |
|---|---|---|---|---|
| Dataset | Domain one | Domain two | Domain one | Domain two |
| Baseline | 1.200 | ≈2.30 | 3.4 | 4.00 |
| Candidate | 5.600 | 6.70 | 8.9 | 10 |
```

```yaml
evidence:
  evidence/tables/stacked.md:
    metric: {name: score}
    layout:
      stacked_headers:
        header_label: Language Model
        header_axis: model
        rows:
          - {row_label: Dataset, axis: dataset}
        row_axis: method
```

The `≈2.30` cell becomes `score` at
`{method: Baseline, model: Model A, dataset: Domain two}`, approximate. Missing,
reordered, or ragged header rows and duplicate full column coordinates are errors.

`layout.schema_headers` keeps a lone header row with no separator or data, such
as a schema description, out of the cells. Give its exact section and columns:

```yaml
evidence:
  evidence/results/runs.md:
    metric: {axis: column}
    layout:
      schema_headers:
        - section: Schema
          columns: [run_id, source, model, score]
```

Tables without a declared layout keep the ordinary rules.

### Projections

A projection reads one component of the cells it selects and maps it to a
metric and complete coordinates. `where` matches the original parsed
coordinates, before `axes` and `labels`; `at` is the full target coordinate set
and inherits nothing from the entry. A projection never copies a number into
the spec, and a selector that matches nothing is an error.

| `source.kind` | Reads | Ordinary reading of the cell |
|---|---|---|
| `qualified_scalar` | `up to 4.7×`, `4.7×`, `4.7× higher`: the scalar | Replaced |
| `inline_code_scalar` | `` `0.7500` ``: one scalar in an inline-code span | Replaced |
| `parenthetical_percentage` | `68.53%` in `89.98 (68.53%)` | Kept; adds a second measurement |
| `numeric_axis` | A numeric key column value, with `axis`, `column` (0-based), `role: measurement`, and `unit` | Kept; adds a measurement |

```yaml
evidence:
  evidence/results/speed.md:
    metric: {name: reported_value}
    projections:
      - where: {Arm: peak, column: Value}
        metric: speedup
        at: {arm: peak}
        source: {kind: qualified_scalar}
```

For a cell `up to 4.7×` this gives `speedup` at `{arm: peak}` = 4.7 with
precision 0.1, and the raw text `up to 4.7×` and its line stay with the
measurement.

Each projected measurement keeps its raw text, line, and the precision of the
token it came from. Percentages keep the source scale (`68.53`, not
`0.6853`). Only a complete supported token is read: an inline-code cell must
be one balanced code span holding one scalar, so `` `0.75` official ``,
`` `0.75 / 0.80` `` or `` `0.75 ± 0.01` `` are `invalid_projection` errors,
and `` `≈0.7500` `` stays approximate. A `numeric_axis` reads the whole key
cell as a number; it never pulls digits out of a name such as `model64`, and
its `unit` records your reading of the source and converts nothing. Two
projections of one source component and duplicate target coordinates are
errors.
[Numeric and count constraints](numeric-constraints.md#values-inside-formatted-cells)
shows every source kind at work.

### Qualifications

A qualification marks the selected cells approximate because the source says
so. The quote must occur on the cited line and contain `≈`, `~`, or the word
approximate, approximately, or approximation:

```yaml
evidence:
  evidence/tables/clip.md:
    metric: {name: score}
    qualifications:
      - where: {column: Approximate Score (%)}
        qualification:
          kind: approximate
          line: 3
          quote: Approximate Score (%)
```

Every matching measurement is then `approximate: true` and carries the quote
in `source.qualifications`. Qualifications only add uncertainty; they never
clear an approximate marker or supply a tolerance.

## Labels

`labels` maps, per canonical axis, a spelling to the canonical value it stands
for. The key `metric` merges metric names. Labels apply once: a canonical value
may not also be a spelling on the same axis.

```yaml
labels:
  method: {"Ours (full)": Ours, "Ours-full": Ours}
  metric: {Acc: acc}
```

## Claims and properties

Each item of `claims` tests one claim:

| Field | Meaning |
|---|---|
| `claim_id` | A claim of `logic/claims.md`. Each claim appears at most once. |
| `properties` | At least one property. The claim holds when every property holds. |
| `provenance` | Optional `{author, model}`: who declared the test. |
| `families` | Optional experiment families that can produce cases: `family_id`, `version`, and `params`. |

A claim with nothing checkable is left out rather than listed with no properties.

On disk a property is one flat mapping. `kind` routes it to an installed
relation, and every other key belongs to that relation's domain:

```yaml
claims:
  - claim_id: C07
    provenance: {author: jane@example.org}
    properties:
      - kind: invariant
        metric: acc
        statistic: max_deviation
        absolute_tolerance: 0.5
    families:
      - family_id: seed_resampling
        version: "1"
        params: {metric: acc, n_seeds: 5}
```

Loading the spec checks only this shape. The relation checks its domain when
the property is bound, which `aratest validate` does for every property.
[Relations and families](relations.md) lists every kind and its keys, and
`aratest catalog --kind KIND` prints a kind's domain schema.

!!! warning "Quote YAML values that must be strings"
    Coordinates, axis values, and versions are strings. Write `at: {seed: "1"}`,
    `in_scope: ["2019", "2020"]`, and `version: "1"`; unquoted they are numbers
    and fail validation. YAML also reads `null`, `true`, `yes`, `no`, `on`, and
    `off` as non-strings, so quote them as keys or values that are names, as in
    `"null": Shuffle the labels`.

## Loading errors

`aratest test` keeps going when a problem below concerns only some claims or
one evidence file; see [Invalid declarations and evidence
entries](../cli.md#invalid-declarations-and-evidence-entries). It still stops,
without any verdict, when the spec is not UTF-8 YAML, repeats a key or a claim,
has another format version, has an invalid `evidence` or `labels` section, or
has a claim without a readable `claim_id`, and when `logic/claims.md` cannot be
read. `aratest validate` and `aratest evidence` stop at every problem in this
section. In Python, `AraArtifact.load` raises the errors below, unless you pass
`isolate_problems=True`.

A spec that cannot be loaded raises `SpecError`, and the CLI exits with code 2.
Every problem found is listed with one of these reasons:

| Reason | When |
|---|---|
| `invalid_file` | The file is missing, unreadable, not UTF-8 YAML, not a mapping, has a non-integer `format_version`, repeats a key, lists a claim twice, or fails validation. |
| `unsupported_version` | `format_version` is an integer other than 7. |
| `unknown_claim` | A claim ID that `logic/claims.md` does not have. |
| `claims_unreadable` | `logic/claims.md` cannot be read or [parsed](claims-file.md#rejected-content). |

```console
$ aratest validate my-ara
error: 1 spec problem(s):
- unknown_claim: aratest/spec.yaml: claim 'C09' is not in logic/claims.md
```

When the spec loads but its evidence files do not read cleanly, loading raises
`EvidenceMapError` with every problem, by path:

| Reason | When |
|---|---|
| `missing_file`, `unsafe_path` | The file does not exist, or resolves outside the ARA or is not a regular file. |
| `unparseable` | The Markdown has no table, a malformed table, or an unmatched declared layout. |
| `invalid_number` | A number overflows, or an exact count is marked approximate. |
| `unknown_axis`, `missing_metric_axis`, `axis_collision` | `axes` or `metric` names an axis the file does not have, or two axes end up with one name. |
| `duplicate_coordinate` | Two measurements of one file share a metric and coordinates. |
| `invalid_projection`, `invalid_qualification`, `unmatched_selector`, `duplicate_source` | A projection or qualification is malformed, matches nothing, or reads one component twice. |

```console
$ aratest validate my-ara
error: 2 evidence map problem(s):
- evidence/tables/missing.md: missing_file: no such file
- evidence/tables/table2_main.md: unknown_axis: renamed axis 'Model' is not a parsed axis of the file
```

A spec that loads can still hold properties that do not bind. `aratest
validate` reports each in `property_problems` with its claim, its 0-based
`property_index`, and a reason: `unclassified` (no installed relation has the
kind), `pending` (a kind reserved for a relation not yet implemented),
`invalid_domain` (the relation rejects the domain), or `missing_evidence` (an
operand selects no measurement or several). For
example, a `ratio_ge` comparator without a `ratio` gives `invalid_domain` with
the detail `... is not a valid ConsistencyDomain: $: Value error, the 'ratio_ge'
comparator requires a ratio`.
