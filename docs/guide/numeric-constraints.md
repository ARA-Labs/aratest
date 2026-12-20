# Numeric and count constraints

Two relations check arithmetic claims against the numbers an ARA reports:

- `numeric_constraint` checks a finite arithmetic statement over reported
  values: a bound on a difference, a ratio that rounds to a stated
  percentage, a mean over datasets, one term compared with another. It reads
  each value with its printed precision and decides on exact rational
  intervals.
- `reported_count` checks exact integer counts such as `0 / 25`, kept apart
  from rounded rates.

Both are reported relations: `aratest test` checks them on the ARA's
evidence with no experiment. They check that the reported numbers are
consistent with the claim as declared. They say nothing about statistical
significance, causes, or a population the ARA did not report.

This page uses one table, `evidence/tables/latency.md`:

```markdown
# Latency (ms)

| Method | A | B | C |
|---|---|---|---|
| Baseline | 12.40 | 8.10 | 20.0 |
| Ours | 9.80 | 6.20 | 15.5 |
```

read by this evidence map entry (see the [spec file reference](spec-file.md)
for the full evidence map):

```yaml
evidence:
  evidence/tables/latency.md:
    metric: {name: latency}
    axes: {Method: method, column: dataset}
```

## A first numeric property

Claim `C01` says "Ours cuts latency by at least 2 ms on every dataset". The
property lists one member per dataset, each the difference Baseline minus
Ours, and one predicate shared by all members:

```yaml
claims:
  - claim_id: C01
    properties:
      - kind: numeric_constraint
        unit: ms
        members:
          - member_id: A
            left:
              operation: difference
              operands:
                - subject: {metric: latency, at: {method: Baseline, dataset: A}}
                  reference: {metric: latency, at: {method: Ours, dataset: A}}
          - member_id: B
            left:
              operation: difference
              operands:
                - subject: {metric: latency, at: {method: Baseline, dataset: B}}
                  reference: {metric: latency, at: {method: Ours, dataset: B}}
          - member_id: C
            left:
              operation: difference
              operands:
                - subject: {metric: latency, at: {method: Baseline, dataset: C}}
                  reference: {metric: latency, at: {method: Ours, dataset: C}}
        predicate: {mode: bound, comparator: ge, threshold: 2}
```

```console
$ aratest test lat-ara --claim C01
ARA: lat-ara

C01: violated
  numeric_constraint@1: violated (witnesses: B)
    refinement: inconsistency
    note: 2 of 3 members certainly pass (min_pass=3); uncertain members: []
  record: .aratest/records/4e3af59e652f745c7ef3a6b621e2dc7a84d42a284d3fb7a2c48b3f4ed784b679.json

0 hold, 1 violated, 0 undecided; exit code 1
```

On dataset B the cut is 8.10 - 6.20 = 1.90 ms. The witness is the member ID,
and its detail (a JSON string in `--format json`) holds the whole
calculation: both source measurements with their raw text and line, every
interval as an exact fraction, the predicate, and the reason. It ends with:

```json
  "comparison_interval": [
    "189/100",
    "191/100"
  ],
  "target_band": null,
  "outcome": "fail",
  "reason": "the full interval contradicts the predicate"
}
```

## Members and terms

A `numeric_constraint` property has these fields:

| Field | Meaning |
|---|---|
| `unit` | A label for the scale of the result, such as `ms` or `percentage points`. It is not interpreted or converted. |
| `members` | The complete, nonempty list of members. Each has a unique `member_id`, a `left` term, and a `right` term only under a `compare` predicate. |
| `predicate` | One predicate that decides every member (next section). |
| `min_pass` | Optional: how many members must pass. Omitted, every member must. |

A term applies one operation to each of its `operands`, then one reduction
over the results:

| `operation` | Operand fields | Result |
|---|---|---|
| `value` | `subject` | The reported value. |
| `difference` | `subject`, `reference` | Subject minus reference. |
| `distance` | `subject`, `reference` | The absolute difference. |
| `ratio` | `subject`, `reference` | Subject divided by reference. |

| `reduction` | Operands | Result |
|---|---|---|
| `single` (default) | exactly one | That operand's result. |
| `mean` | one or more | The unweighted mean. |
| `min` | one or more | The minimum. |
| `max` | one or more | The maximum. |

Each `subject` and `reference` is a selector: a `metric` and an `at` map of
coordinates. It must select exactly one measurement; `at` may name only some
of the coordinates as long as one measurement matches. A paired operand's
subject and reference must use the same metric and select different cells.
Every operand counts: a missing or ambiguous selector is never replaced by
zero or dropped from a mean.

There are no nested terms, weights, literal operands, or free-form
expressions. A mean of differences is expressible; a ratio of two means is
not. `unit` is only a label, so check from the source that the values you
combine share a scale.

Run [`aratest evidence ARA_DIR`](../cli.md#aratest-evidence) to see the exact
metric and coordinate names your selectors can use.

## Predicates

| Predicate | Fields | A member passes when |
|---|---|---|
| `{mode: bound, comparator, threshold}` | `comparator` is `gt`, `ge`, `lt` or `le`; `threshold` is a finite number | its left term is certainly on the right side of `threshold`. |
| `{mode: rounded, target, quantum}` | finite `target` that is a whole multiple of a positive `quantum` | its left term certainly lies in the open band `(target - quantum/2, target + quantum/2)`, or it is one unreduced cell printed as `target` at precision `quantum`. |
| `{mode: compare, comparator}` | `comparator` as above | `left - right` is certainly on the right side of zero. |

A term's result is an interval `[l, u]` (next section), and every decision
uses the whole interval:

| Comparator | Pass | Fail | Otherwise |
|---|---|---|---|
| `gt` | `l > b` | `u <= b` | inconclusive |
| `ge` | `l >= b` | `u < b` | inconclusive |
| `lt` | `u < b` | `l >= b` | inconclusive |
| `le` | `u <= b` | `l > b` | inconclusive |

So a possible tie never establishes a strict comparison. `rounded` passes when
the interval lies inside the open band, fails when they do not overlap, and
is inconclusive otherwise; touching at one endpoint is overlap. An endpoint of
the band is a tie, and different tie rules print it differently: at quantum
`0.01`, the value `1.125` prints as `1.12` or `1.13`. So no interval that
reaches an endpoint passes, and `rounded` holds under every tie rule. The one
exception is a single cell, with no operation or reduction, whose printed value
is `target` at precision `quantum`: it is the target by identity. A mean of two
cells printed `1.0` and `1.2` spans `[1.05, 1.15]`, which fills the band of
`1.1` at quantum `0.1` but is inconclusive: under round-half-to-even, latent
values `1.05` and `1.25` print as `1.0` and `1.2`, and their mean `1.15`
prints as `1.2`. A `target` off the `quantum` grid, such as `1.05` at quantum
`0.1`, is not a printed value and fails validation.

A `compare` member names both terms:

```yaml
- kind: numeric_constraint
  unit: ms
  members:
    - member_id: B
      left:
        operation: value
        operands:
          - subject: {metric: latency, at: {method: Ours, dataset: B}}
      right:
        operation: value
        operands:
          - subject: {metric: latency, at: {method: Baseline, dataset: B}}
  predicate: {mode: compare, comparator: lt}
```

## Printed precision and interval arithmetic

A reported value `v` printed with quantum `q` stands for the interval
`[v - q/2, v + q/2]`: `8.10` is `[8.095, 8.105]`, `20.0` is `[19.95, 20.05]`.
Values, precisions and literals are converted to exact fractions, and the
operations use interval arithmetic:

```text
difference  [s_low - r_high, s_high - r_low]
distance    the absolute value of the difference interval (low end 0 if it spans 0)
ratio       [min, max] of the four endpoint quotients; needs r_low > 0
mean        the mean of the low ends, and the mean of the high ends
min, max    the min (max) of the low ends, and of the high ends
```

A ratio whose denominator interval touches or crosses zero, or is negative,
makes its member inconclusive. Intervals that share a source cell are
combined conservatively; no independence is assumed.

Precision can leave a member undecided. On dataset C the cut is
`20.0 - 15.5`, the interval `[4.45, 4.55]`, so a claim `C04`, "Ours cuts
latency on dataset C by at least 4.5 ms" (one member `C`, `threshold: 4.5`),
is neither certain nor refuted:

```console
$ aratest test lat-ara --claim C04
...
C04: undecided
  numeric_constraint@1: inconclusive
    refinement: inconclusive
    note: 0 of 1 members certainly pass (min_pass=1); uncertain members: ['C']
```

A contributor marked approximate (`~0.05`, `≈0.05`, or a
[source qualification](#source-qualifications)) makes its member
inconclusive, whatever its printed value. So is a member that subtracts,
averages, or compares numbers of which only some have a percent sign, or that
divides a number with the sign by one without it. A reported spread such as
`3.00 ± 0.20` is kept with the measurement but is not used as a tolerance.
No epsilon or inferred precision is ever added to force a decision.

## Percentage claims as ratios

Write literals in the scale of the source. A difference of percent-scale
cells is in percentage points. For a relative change, use a `ratio` term with
the orientation the claim implies and convert the percentage:

```text
a ratio reported as r%               target = r / 100
an increase of r% (new / old)        target = 1 + r / 100
a reduction of r% (new / old)        target = 1 - r / 100
a percentage printed with quantum q  ratio quantum = q / 100
a reduction of at least 20%          new / old <= 0.8
```

A reduction reverses the inequality: a larger reduction is a smaller ratio.
Compute converted literals in decimal, not binary floating point, and take
targets and quanta from the claim or the source's reporting convention, never
from the value you observe.

"Ours reduces latency by at least 20% on average over the three datasets" is
a mean ratio Ours / Baseline of at most 0.8:

```yaml
- claim_id: C02
  properties:
    - kind: numeric_constraint
      unit: latency ratio (Ours / Baseline)
      members:
        - member_id: mean ratio
          left:
            operation: ratio
            reduction: mean
            operands:
              - subject: {metric: latency, at: {method: Ours, dataset: A}}
                reference: {metric: latency, at: {method: Baseline, dataset: A}}
              - subject: {metric: latency, at: {method: Ours, dataset: B}}
                reference: {metric: latency, at: {method: Baseline, dataset: B}}
              - subject: {metric: latency, at: {method: Ours, dataset: C}}
                reference: {metric: latency, at: {method: Baseline, dataset: C}}
      predicate: {mode: bound, comparator: le, threshold: 0.8}
```

"On dataset A, Ours reduces latency by 21%" is claim `C03`: one `ratio`
member for dataset A with `predicate: {mode: rounded, target: 0.79, quantum:
0.01}`. The ratio's interval, `[9.795 / 12.405, 9.805 / 12.395]`, lies inside
the band `[0.785, 0.795]`:

```console
$ aratest test lat-ara
...
C02: holds
  numeric_constraint@1: holds
    refinement: holds
    note: 1 of 1 members certainly pass (min_pass=1); uncertain members: []

C03: holds
  numeric_constraint@1: holds
    refinement: holds
    note: 1 of 1 members certainly pass (min_pass=1); uncertain members: []
...
```

## Thresholds over a population

`members` is the whole population the claim speaks about. Each member casts
one vote, however many cells its terms read. With `k = min_pass` (or the
number of members when it is omitted), `p` members that certainly pass, and
`u` members that are observed but inconclusive:

```text
holds         p >= k
violated      p + u < k
inconclusive  otherwise
```

`min_pass` is a strict integer from 1 to the number of members. "Ours cuts
latency by at least 2 ms on at least two of the three datasets" adds
`min_pass: 2` to the `C01` property above, and then holds:

```console
$ aratest test lat-ara --claim C01
...
C01: holds
  numeric_constraint@1: holds
    refinement: holds
    note: 2 of 3 members certainly pass (min_pass=2); uncertain members: []
```

These rules apply only once every member is observed. A member whose
selectors find no measurement, or more than one, stops binding, and the
property is `no verdict (missing_evidence)` rather than a vote short. Here
member `A` selects only `{dataset: A}`, which matches both methods, and member
`D` names a dataset the table does not have:

```console
$ aratest test lat-ara
...
C01: undecided
  numeric_constraint@1: no verdict (missing_evidence): member 'A' left[0].subject: metric 'latency' at {'dataset': 'A'} selected 2 measurements; member 'D' left[0].subject: metric 'latency' at {'method': 'Ours', 'dataset': 'D'} selected 0 measurements
```

## Aliases

Renaming a member or respelling a selector never adds a vote:

- Two members with the same expression are rejected when the property binds,
  even if their selectors list coordinates in another order: `aratest test`
  leaves the claim undecided with `invalid spec: ... member expressions must be
  unique` (exit 2),
  and `aratest validate` reports `invalid_domain`. Operand order does not
  matter for `mean`, `min` and `max`, a one-operand reduction is the same as
  `single`, and `distance` operands are unordered.
- Selectors that differ but resolve to the same cells are found when the
  property binds, and the property is `no verdict` (`member 'two' repeats a
  resolved member expression`).
- One cell cannot be both subject and reference of an operand, and a
  reduction cannot repeat an operand. One reference shared by genuinely
  different comparisons is fine.

Repeated observations of one member count once; observations of one member
that disagree make it inconclusive.

## Values inside formatted cells

A number inside a richer cell, such as `up to 4.7×`, `89.98 (68.53%)` or
`` `0.7500` ``, is read with an evidence map entry's `projections`;
[Projections](spec-file.md#projections) in the spec file reference lists
every source kind and its rules. This entry reads three of them:

```yaml
evidence:
  evidence/tables/summary.md:
    metric: {name: reported_value}
    axes: {Arm: arm}
    projections:
      - where: {Arm: peak, column: Value}
        metric: speedup
        at: {arm: peak}
        source: {kind: qualified_scalar}
      - where: {Arm: selected, column: Value}
        metric: selected_share
        at: {arm: selected}
        source: {kind: parenthetical_percentage}
      - where: {Arm: reference, column: Value}
        metric: score
        at: {arm: official}
        source: {kind: inline_code_scalar}
```

For a table with the rows `up to 4.7×`, `89.98 (68.53%)` and `` `0.7500` ``,
`aratest evidence` reports these measurements, condensed here to metric,
coordinates, value, precision and raw text:

```text
speedup         {arm: peak}                      4.7    0.1     'up to 4.7×'
selected_share  {arm: selected}                  68.53  0.01    '89.98 (68.53%)'
reported_value  {arm: selected, column: Value}   89.98  0.01    '89.98 (68.53%)'
score           {arm: official}                  0.75   0.0001  '`0.7500`'
```

"Up to" stays in the raw text: decide from the source whether it states a
maximum or a bound before you use it in a claim.

### Source qualifications

When the source says a column is approximate in its header or text rather
than on each value, declare a
[qualification](spec-file.md#qualifications):

```yaml
evidence:
  evidence/tables/scores.md:
    metric: {name: score}
    axes: {Method: method}
    qualifications:
      - where: {column: Approximate Average Score (%)}
        qualification:
          kind: approximate
          line: 1
          quote: Approximate Average Score (%)
```

Every matching measurement is then approximate, so a numeric member that
reads it is inconclusive.

### Table layouts

Tables whose column coordinates span several header rows, and standalone
schema rows that are not data, are read with an entry's `layout`
(`stacked_headers`, `schema_headers`). See
[Layouts](spec-file.md#layouts) in the spec file reference. A layout never changes a cell's
text, position or precision.

## Exact counts

A cell such as `0 / 25` is an exact count. Set `include_counts: true` on an
evidence entry to read such cells as counts; without it they are skipped.
Counts never become scalar measurements: `aratest evidence` lists them under
`measurements.counts`, with integer `numerator` and `denominator`, the
original `column`, and the source. An approximate source cannot supply a
count.

`reported_count` checks one integer predicate against the numerator of every
member. Each member selects one count and states the denominator the source
gives:

```yaml
format_version: 7
evidence:
  evidence/tables/attacks.md:
    metric: {name: successes}
    axes: {Arm: arm, column: target}
    include_counts: true
claims:
  - claim_id: C01
    properties:
      - kind: reported_count
        members:
          - member_id: target-A
            selector: {metric: successes, at: {arm: Model, target: A}}
            denominator: 25
          - member_id: target-B
            selector: {metric: successes, at: {arm: Model, target: B}}
            denominator: 25
        predicate: {comparator: eq, target: 0}
```

With the row `| Model | 0 / 25 | 1 / 25 |`:

```console
$ aratest test cnt
ARA: cnt

C01: violated
  reported_count@1: violated (witnesses: target-B)
    refinement: inconsistency
    note: all 2 members observed; an exact numerator predicate failed
...
```

The predicate's `comparator` is `eq`, `lt`, `le`, `gt` or `ge`, and `target`
is a strict integer. Every member must pass; there is no `min_pass`. A
member that finds no count or several, a count whose denominator differs
from the declared one (`observed denominator 25, required 20`), or two
members that read the same physical cell (same file, line and column, however
they are named) stop binding, and the property is `no verdict`. The witness
detail keeps the observed count and its source.

Numeric and count cases carry their source measurements or counts in full,
and the binding keeps a snapshot of them, so a saved record replays without
the ARA (see [`aratest replay`](../cli.md#aratest-replay)).

Zero observed failures out of 25 describes the sample; it does not show that
the failure rate is zero. If the claim also states a rounded rate, check that
with a separate `numeric_constraint` property.

## From Python

`aratest test` is the usual entry point. To check from Python, bind each
declaration and generate its cases from the reported evidence:

```python
from pathlib import Path

from aratest.ara import AraArtifact
from aratest.catalog import NUMERIC_CONSTRAINT, NumericCase
from aratest.claims import RelationRegistry, bind, check
from aratest.generators import ReportedEvidence

artifact = AraArtifact.load(Path("lat-ara"))
registry = RelationRegistry([NUMERIC_CONSTRAINT])
for declaration in artifact.declarations():
    bound = bind(declaration, artifact, case_model=NumericCase, relations=registry)
    batch = ReportedEvidence(declaration, artifact, relations=registry).generate()
    result = check(bound, batch)
    print(declaration.claim_id, result.outcome.tag, result.note)
```

This prints the same outcomes as `aratest test lat-ara`, for example
`C02 holds 1 of 1 members certainly pass (min_pass=1); uncertain members: []`.

The domain models (`NumericDomain`, `NumericMember`, `NumericTerm`,
`NumericSelector`, `ReportedCountDomain`, and the rest) are in
`aratest.catalog.reported`; see the [catalog reference](../reference/catalog.md).
