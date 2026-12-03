# Relations and families

A property in [`spec.yaml`](spec-file.md) names a relation by its `kind`; every
other key of the property is the relation's domain. A relation decides its
property from cases: pairs of reported numbers, runs of an experiment, or saved
outputs. An experiment family describes how an agent produces cases for the
relations that need runs.

aratest installs twelve relations and four families. Print their schemas, as
JSON, with `aratest catalog`; `aratest catalog --kind KIND` limits the
relations it prints to that one kind.

| Kind | Decides | Cases from |
|---|---|---|
| [`consistency`](#consistency) | A treatment compares to a baseline at every in-scope value. | Reported evidence |
| [`comparative`](#comparative) | A subject compares to a reference in scope, and widened values are checked against the claim's text. | Reported evidence |
| [`compound_consistency`](#compound_consistency) | Per group, a consistency scan plus a one-sided check at an ID value. | Reported evidence |
| [`best_baseline_consistency`](#best_baseline_consistency) | A treatment beats every baseline the evidence reports. | Reported evidence |
| [`numeric_constraint`](#numeric_constraint) | Arithmetic over selected reported numbers satisfies a bound. | Reported evidence |
| [`reported_count`](#reported_count) | Exact reported counts satisfy an integer predicate. | Reported evidence |
| [`reference_agreement`](#reference_agreement) | Saved implementation outputs agree with saved reference outputs. | Saved outputs |
| [`invariant`](#invariant) | Varying a nuisance factor leaves a statistic of the runs in a band or tolerance. | Experiment (`RunBatch`) |
| [`monotonic`](#monotonic) | The metric moves one way along a swept setting. | Experiment (`RunBatch`) |
| [`threshold`](#threshold) | Under an imposed null, the rate stays in a band, beside a positive control. | Experiment (`NullBatch`) |
| [`differential`](#differential) | Substituting one value moves the metric by at least a declared effect. | Experiment (`RunPair`) |
| [`equivalence`](#equivalence) | Substituting one value changes a paired rate by less than a margin. | Experiment (`RunPair`) |

`aratest test` decides the reported-evidence relations directly from the ARA.
The others get no verdict until cases are supplied (see
[Experiments](experiments.md)). Here `C02` is the [`comparative`](#comparative)
example below, on a claim whose conditions say "Does not hold on C.", and `C08`
is the [`monotonic`](#monotonic) example:

```console
$ aratest test demo --claim C02 --claim C08 --no-records
ARA: demo

C02: holds
  comparative@2: holds
    refinement: documented_boundary
    note: the relation holds in scope, but widening flips it at dataset in [C], which the claim's text declares

C08: undecided
  monotonic@1: no verdict (missing_evidence): not checked on reported evidence: kind 'monotonic' needs aratest.run-batch@1 cases from an experiment

1 hold, 0 violated, 1 undecided; exit code 4
```

The examples on this page use these two evidence tables:

```markdown
| Method | A | B | C |
|---|---|---|---|
| Ours | 81.2 | 76.9 | 60.1 |
| Base | 78.4 | 74.0 | 61.0 |
| Other | 79.0 | 75.5 | 59.3 |
```

```markdown
| Model | Method | ID | Shift-1 | Shift-2 |
|---|---|---|---|---|
| ResNet | Ours | 90.1 | 70.2 | 65.0 |
| ResNet | Base | 90.3 | 66.0 | 61.2 |
| ViT | Ours | 92.0 | 74.5 | 70.1 |
| ViT | Base | 92.1 | 71.0 | 68.3 |
```

mapped as:

```yaml
evidence:
  evidence/tables/main.md:
    metric: {name: acc}
    axes: {Method: method, column: dataset}
  evidence/tables/shift.md:
    metric: {name: acc}
    axes: {Model: model, Method: method, column: split}
```

## Comparisons of reported numbers

The four pair relations compare two reported measurements at a time. They share
these keys:

| Key | Meaning |
|---|---|
| `metric` | The metric of both sides. |
| `over` | The axis the comparison iterates over. |
| `in_scope` | The values of `over` the claim covers; nonempty, no duplicates. |
| `where` | Optional coordinates both sides share. |
| `comparator` | `gt`, `ge`, `lt`, `le`; or `ratio_ge`, `ratio_le` with a `ratio`. |
| `ratio` | A finite positive factor, required by and only allowed with a ratio comparator. |

Each side (`treatment`/`baseline` or `subject`/`reference`) adds its own
coordinates. A side plus `where` plus the `over` value must select exactly one
measurement: a selector that matches none or several is reported as
`missing_evidence` when the property binds. Neither `where` nor a side may pin
the `over` axis.

One pair passes, fails, or is inconclusive:

- If either number is approximate, the pair is inconclusive. So is a pair in
  which only one number is printed with a percent sign.
- A printed number can be off by half a unit of its last printed place. The
  pair is decided only if the answer is the same for every pair of values that
  would print this way. For example, 80 against 79.5 is inconclusive, because
  79.50 and 79.54 print the same. Equal prints are always inconclusive. Two
  different numbers with the same number of decimals are always decided. A
  reported `±` spread is not used.
- `ratio_ge` and `ratio_le` compare the subject with `ratio` times the
  reference. They need a nonnegative subject and a positive reference;
  otherwise the pair is inconclusive. The reference's rounding error is also
  multiplied by `ratio`.

### consistency

`treatment <comparator> baseline` at every `in_scope` value of `over`, or at
least `min_pass` of them.

```yaml
- kind: consistency
  metric: acc
  over: dataset
  in_scope: [A, B]
  treatment: {method: Ours}
  baseline: {method: Base}
  comparator: gt
```

Without `min_pass`, any failing value violates the claim (`inconsistency`), then
any inconclusive value makes it inconclusive, else it holds. With `min_pass: k`
(1 to the number of in-scope values), `k` passes hold; passes plus inconclusive
values reaching `k` are inconclusive; anything less is an `inconsistency`.

### comparative

`subject <comparator> reference` at every `in_scope` value, plus the `widen`
values outside the declared scope. A widened value where the comparison fails
is classified against the claim's own text (its conditions, or its statement
when it has none).

```yaml
- kind: comparative
  metric: acc
  over: dataset
  in_scope: [A, B]
  widen: [C]
  subject: {method: Ours}
  reference: {method: Base}
  comparator: gt
```

Refinements, first match wins: `scope_flip` (an in-scope failure, violated);
`inconclusive` (an in-scope pair cannot be asserted); `over_claim` (a widened
failure the claim's text does not declare, violated); `inconclusive` (a widened
failure the text is ambiguous about); `documented_boundary` (every widened
failure is declared, for example "does not hold on C", holds); else `holds`.
`widen` may not repeat an `in_scope` value.

### compound_consistency

Per group, a `consistency` scan over `in_scope`, and a one-sided check at
`id_value` that fails only when the treatment moves in the degrading direction
by more than `id_tolerance`. The ID check follows the same rounding rule: it is
inconclusive if the printed digits do not settle it, and without a tolerance
equal prints are inconclusive.

```yaml
- kind: compound_consistency
  metric: acc
  over: split
  in_scope: [Shift-1, Shift-2]
  treatment: {method: Ours}
  baseline: {method: Base}
  comparator: gt
  group: model
  groups: [ResNet, ViT]
  id_value: ID
  id_comparator: ge
  id_tolerance: 0.5
```

`group` names the grouping axis and `groups` its values; `comparator` and
`id_comparator` are `gt`, `ge`, `lt`, or `le`; `min_pass` is optional. Refinements:
`inconsistency` (a group's scan fails), `inconclusive`, `weakened` (every scan
holds but an ID value degrades beyond the tolerance, violated), `inconclusive`,
else `holds`.

### best_baseline_consistency

The treatment beats every other value of `baseline_axis` that the measurements
report, at each in-scope value. The cohort of baselines is read from the
evidence, so a baseline added to the table joins it.

```yaml
- kind: best_baseline_consistency
  metric: acc
  over: dataset
  in_scope: [A, B]
  treatment: {method: Ours}
  baseline_axis: method
  comparator: gt
```

`treatment` must pin `baseline_axis`, and `where` may not. Optional keys:
`exclude` (baselines to leave out), `min_pass`, and `group` with `groups` to
decide per group, with `group_overrides` giving a group its own `in_scope` and
`min_pass`. A value passes only when every baseline in the cohort passes; any
failing baseline fails it. Refinements: `inconsistency`, `inconclusive`, `holds`.

### numeric_constraint

Finite arithmetic (`value`, `difference`, `distance`, `ratio`, with an optional
`mean`, `min`, or `max` reduction) over explicitly selected measurements, checked
against a `bound`, a `rounded` reporting band, or a `compare` between two terms.
Printed precision becomes an exact interval. See
[numeric and count constraints](numeric-constraints.md).

```yaml
- kind: numeric_constraint
  unit: accuracy points
  members:
    - member_id: gain on A
      left:
        operation: difference
        operands:
          - subject: {metric: acc, at: {method: Ours, dataset: A}}
            reference: {metric: acc, at: {method: Base, dataset: A}}
  predicate: {mode: bound, comparator: ge, threshold: 2}
```

### reported_count

Exact integer predicates (`eq`, `lt`, `le`, `gt`, `ge`) over a complete
population of reported `k / n` counts, each with its declared denominator. The
evidence entry needs `include_counts: true`; this example reads a table
`| Arm | A | B |` with the row `| Model | 0 / 25 | 0 / 25 |`, mapped with
`metric: {name: failures}` and `axes: {Arm: arm, column: target}`. See
[numeric and count constraints](numeric-constraints.md).

```yaml
- kind: reported_count
  members:
    - member_id: target-A
      selector: {metric: failures, at: {arm: Model, target: A}}
      denominator: 25
    - member_id: target-B
      selector: {metric: failures, at: {arm: Model, target: B}}
      denominator: 25
  predicate: {comparator: eq, target: 0}
```

### reference_agreement

Compares saved outputs of an implementation with saved outputs of a reference
on sealed, registered inputs, exactly or within a source-justified absolute
tolerance. Binding and replay execute nothing. Its domain registers the
obligation, both computations, the inputs, and their digests; see
[reference agreement](reference-agreement.md).

## Relations decided from experiments

These five relations bind nothing from the ARA: the domain is the whole
property, and the cases come from runs. A case is a `RunBatch` (a reference arm
rerun beside treatment runs), a `RunPair` (baseline and substituted runs paired
by unit and repetition), or a `NullBatch` (runs under an imposed null, beside
controls). All arithmetic is exact.

### Controls

Each of these relations takes an optional `controls` list (required for
`threshold`). Each entry names a control the case must carry under `control_id`
and the rule it must meet:

| `rule` | Keys | Passes when |
|---|---|---|
| `value_within` | `band` | Every run of the control has a value in the band. |
| `paired_shift` | `direction`, `min_shift`, optional `reference_within`, `control_within` | Paired with the reference by unit and repetition, the control moves by at least `min_shift`. Only for `invariant` and `monotonic`. |
| `pooled_count_within` | `count` (a band), `trials` | The control's binary samples, pooled, total `trials` with a sum in `count`. |
| `reproduces` | `expected_samples` with `expected_sample_ids`, and/or `expected_evidence_digest` | The control has one successful run matching every given field. |

A band is `{lower: x, upper: y}` with inclusive bounds; either side may be left
out, but not both. A required control that a case does not carry fails. Before
any statistic, the relation is inconclusive when it saw no cases (`no_cases`),
rejected a case for another metric or setting (`rejected_cases`), saw a
`reproduces` control fail (`baseline_not_reproduced`), saw another control fail
(`controls_failed`), or read a run that ended in an error (`incomplete_runs`).

### invariant

Over `RunBatch` cases: varying a nuisance factor, such as the seed or the row
order, leaves a `statistic` of the runs where the claim says.

| `statistic` | Keys | Holds when |
|---|---|---|
| `mean` | `band`, optional `include_reference` | The exact mean of the runs lies in the band. |
| `each` | `band`, optional `include_reference` | Every run lies in the band. |
| `paired_delta_mean` | optional `band` | The mean of treatment minus reference, paired by unit and repetition, lies in the band. Without a band it is only reported. |
| `paired_agreement` | `relative_tolerance`, `absolute_tolerance`, `minimum_agreement` | At least that fraction of treatment runs lie within `relative_tolerance * abs(reference) + absolute_tolerance` of their reference. |
| `max_deviation` | `absolute_tolerance` (positive) | The largest absolute treatment-minus-reference difference is below the tolerance; equal is inconclusive. |

Each statistic accepts only the keys it reads. `include_reference` (default
`true`) also reads the reference runs for `mean` and `each`.

```yaml
- kind: invariant
  metric: acc
  statistic: mean
  band: {lower: 75, upper: 80}
  controls:
    - rule: paired_shift
      control_id: shuffled_labels
      direction: decrease
      min_shift: 20
```

Here a run with shuffled labels must score at least 20 points below its paired
reference run, which shows the runs can detect a real change. A family requests
the control by the same `control_id` (see [Experiment families](#experiment-families)).

### monotonic

Over `RunBatch` cases: each run becomes a point, the numeric value of its
`axis` setting and its metric. Points with the same axis value are averaged,
and the largest step against `direction` (`non_decreasing` or
`non_increasing`) is compared with `tolerance` (positive): below holds, equal is
inconclusive, above is violated. Fewer than two axis values are inconclusive.
`include_reference: false` leaves the reference runs out.

```yaml
- kind: monotonic
  metric: acc
  axis: train_fraction
  direction: non_decreasing
  tolerance: 0.2
```

### threshold

Over `NullBatch` cases: with `null_factor` set to `null_level`, where no effect
is expected, the mean of the null runs (`quantifier: mean`) or each null run
(`quantifier: each`) lies in `band`. `controls` must include a positive
control: a `value_within` control whose band has a lower bound above zero. A
failed positive control makes the property inconclusive, whatever the null runs
show.

```yaml
- kind: threshold
  metric: rejection_rate
  null_factor: label_shuffle
  null_level: true
  quantifier: mean
  band: {upper: 0.1}
  controls:
    - rule: value_within
      control_id: planted_effect
      band: {lower: 0.8}
```

### differential

Over `RunPair` cases: substituting `substituted_value` for `baseline_value` of
`factor` changes the metric, averaged over the pairs, by at least `min_effect`
in `direction` (`increase` or `decrease`). It holds (`effect`) or is violated
(`no_effect`). The two values must differ; `1` and `1.0` are the same value.

```yaml
- kind: differential
  metric: acc
  factor: warmup_steps
  baseline_value: 0
  substituted_value: 500
  direction: increase
  min_effect: 1.0
```

### equivalence

Over `RunPair` cases whose runs carry binary per-sample outcomes aligned by
sample ID: the change in rate, `(n10 - n01) / n`, lies strictly within
`margin` of zero. Each discordance probability gets a two-sided
Clopper-Pearson interval at `confidence` (default 0.975, between 0.5 and 1), and
their union bound covers the change with probability at least
`2 * confidence - 1`. The interval inside the margin holds (`equivalent`);
wholly outside is violated (`materially_higher` or `materially_lower`);
touching or straddling the margin is inconclusive (`insufficient_precision`).

```yaml
- kind: equivalence
  metric: solved
  factor: precision
  baseline_value: fp32
  substituted_value: bf16
  margin: 0.05
```

## Experiment families

A family is a versioned recipe an agent follows to produce cases for a claim.
A claim names the families that can test it under `families`, beside its
properties. For the [`differential`](#differential) property above, the claim
entry adds:

```yaml
families:
  - family_id: config_substitution
    version: "1"
    params: {metric: acc, factor: warmup_steps, baseline: 0, substituted: 500, n_units: 5}
```

`version` is a string. `params` must validate against the family, and the claim
needs at least one property whose relation takes the family's cases.
`aratest validate` reports both per family, under `families`.

| Family | Cases | For kinds | Params (required in bold) |
|---|---|---|---|
| `seed_resampling` | `RunBatch` | `invariant`, `monotonic` | **`metric`**, **`n_seeds`** (at least 2, the reference included), `repetitions`, `seed_roles`, `negative_controls` |
| `order_permutation` | `RunBatch` | `invariant`, `monotonic` | **`metric`**, `n_orders`, `scope` (`within_partition` or `global`), `repetitions`, `negative_controls` |
| `config_substitution` | `RunPair` | `differential`, `equivalence` | **`metric`**, **`factor`**, **`baseline`**, **`substituted`**, **`n_units`**, `repetitions`, `record_samples`, `controls` |
| `null_calibration` | `NullBatch` | `threshold` | **`metric`**, **`null`**, **`null_factor`**, **`null_level`**, **`positive_controls`** (at least one), `nuisance_levels`, `repetitions` |

`repetitions` defaults to 1. For `equivalence`, set `record_samples: true` so
the runs carry the per-sample outcomes it reads. A control request is
`{control_id, change}`: `change` tells the agent, in prose, what to run, and
`control_id` is the ID the case reports the control under, so use the
`control_id` that the property's control requirement names:

```yaml
families:
  - family_id: null_calibration
    version: "1"
    params:
      metric: rejection_rate
      "null": Shuffle the labels so the test's null hypothesis holds.
      null_factor: label_shuffle
      null_level: true
      positive_controls:
        - control_id: planted_effect
          change: Add a known effect of size 0.5 to the treatment group.
```

!!! note
    The key `null` must be quoted. Unquoted, YAML reads it as a null key and the
    spec fails to load.

`aratest catalog` prints each family's full instruction to the agent, its
parameter schema, and its case schema. See [Experiments](experiments.md) for
running a family and checking its report.
