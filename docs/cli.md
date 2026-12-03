# Command line

Installing `aratest` puts one command, `aratest`, on your path. It has five
built-in subcommands:

| Command | What it does |
|---|---|
| [`aratest test`](#aratest-test) | Check the declared properties of an ARA's claims. |
| [`aratest replay`](#aratest-replay) | Recheck saved check records with the installed relations. |
| [`aratest catalog`](#aratest-catalog) | Print the installed relations and experiment families as JSON. |
| [`aratest evidence`](#aratest-evidence) | Print parsed evidence as JSON, without deciding anything. |
| [`aratest validate`](#aratest-validate) | Print spec loading and binding diagnostics as JSON. |

Installed plugins can add more; the `dissclaimer` plugin adds
[`aratest continuous`](#plugin-commands).

The examples on this page use a small ARA, `my-ara`, whose
`logic/claims.md` has two claims, `C01` ("Ours beats Base on every dataset")
and `C02`, and whose `evidence/tables/results.md` holds one table:

```markdown
| Method | A | B | C |
|---|---|---|---|
| Ours | 80.1 | 81.0 | 60.0 |
| Base | 70.0 | 71.0 | 72.0 |
```

`aratest/spec.yaml` reads the table as the metric `accuracy` and declares one
property for `C01` (the [spec file reference](guide/spec-file.md) explains
every field):

```yaml
format_version: 7
evidence:
  evidence/tables/results.md:
    metric: {name: accuracy}
    axes: {Method: method, column: dataset}
claims:
  - claim_id: C01
    properties:
      - kind: consistency
        metric: accuracy
        comparator: gt
        treatment: {method: Ours}
        baseline: {method: Base}
        over: dataset
        in_scope: [A, B, C]
```

## `aratest test`

```console
aratest test ARA_DIR [--claim ID]... [--results REPORT.json]
             [--records-dir DIR] [--no-records] [--format text|json]
```

`test` reads `ARA_DIR/aratest/spec.yaml` and checks every declared property of
every claim the spec lists, or only the claims named with `--claim`. Each
property is routed to the relation its `kind` names, bound to the ARA, given
cases built from the numbers the ARA reports, and decided. A claim holds only
when all of its properties hold; one violated property violates it.

| Option | Default | Meaning |
|---|---|---|
| `ARA_DIR` | required | The ARA directory; its `aratest/spec.yaml` declares the properties. |
| `--claim ID` | every claim in the spec | Check only this claim; repeat for several. |
| `--results PATH` | none | Check one `--claim` on the cases of this experiment report JSON file. |
| `--records-dir PATH` | `.aratest/records` | Where records of violated claims are saved. |
| `--no-records` | off | Do not save records of violated claims. |
| `--format text\|json` | `text` | Print text, or one JSON document. |

```console
$ aratest test my-ara
ARA: my-ara

C01: violated
  consistency@2: violated (witnesses: [["dataset","C"]])
    refinement: inconsistency
    note: 2 of 3 in-scope values pass (min_pass=all); hard fails at dataset in [C]
  record: .aratest/records/c84298e48555cd06613a3d49a500564c5aa5d44e304622016d787bb1686d3a3a.json

undeclared claims: C02

0 hold, 1 violated, 0 undecided; exit code 1
```

Each property line shows the relation kind and version (`consistency@2`) and
the outcome. A violation names its witnesses, the cases that failed: here
dataset `C`, where 60.0 is not greater than 72.0. `refinement`, `statistic`
and `note` follow when the relation reports them, and `record` is the saved
record of a violated claim. Claims of `logic/claims.md` that declare no
property are listed as undeclared and do not affect the exit code.

### Properties that cannot be checked

A property that cannot be checked is shown as `no verdict` with a reason, and
its claim is `undecided`; it never lets the claim hold. This covers a kind no
installed relation implements, missing or ambiguous evidence, a relation whose
cases do not come from reported numbers, and a failed or declined experiment.
Here `C02` declares a `numeric_constraint` that holds and a property of an
unknown kind:

```console
$ aratest test my-ara --claim C02
ARA: my-ara

C02: undecided
  numeric_constraint@1: holds
    refinement: holds
    note: 1 of 1 members certainly pass (min_pass=1); uncertain members: []
  made_up_kind: no verdict (unclassified): no relation is installed for kind 'made_up_kind'

0 hold, 0 violated, 1 undecided; exit code 4
```

Generative relations such as `invariant` or `threshold` need cases from an
experiment, and [`reference_agreement`](guide/reference-agreement.md) needs
saved outputs. Without `--results`, `test` reports them as `no verdict
(missing_evidence)` and names the case schema they need.

### Invalid declarations and evidence entries

One mistake in the spec does not cost the other claims their verdicts. `test`
still checks them, reports the mistake, and exits with code 2, even when
another claim is violated. Suppose `C02` uses the `ratio_ge` comparator
without its `ratio`:

```console
$ aratest test my-ara --no-records
error: invalid spec: the domain of claim 'C02' (kind 'consistency') is not a valid ConsistencyDomain: $: Value error, the 'ratio_ge' comparator requires a ratio
ARA: my-ara

C01: violated
  consistency@2: violated (witnesses: [["dataset","C"]])
    refinement: inconsistency
    note: 2 of 3 in-scope values pass (min_pass=all); hard fails at dataset in [C]

C02: undecided
  consistency: no verdict (invalid_declaration): the domain of claim 'C02' (kind 'consistency') is not a valid ConsistencyDomain: $: Value error, the 'ratio_ge' comparator requires a ratio

0 hold, 1 violated, 1 undecided; exit code 2
```

- **An invalid declaration** leaves its whole claim undecided: a domain the
  relation rejects, an item of `claims` that is not valid, or a claim that
  `logic/claims.md` does not have. The claim's other properties are not checked
  either, because a claim is the conjunction of all of its properties. Each
  problem is in the claim's `problems` in the JSON output. With `--claim`, only
  the declarations of the named claims count.
- **An evidence map entry that does not read cleanly** supplies no
  measurements, and every property that may need it is `no verdict
  (missing_evidence)`. A property may need an entry when its domain names a
  metric the entry could supply: a metric the entry names, or any value on an
  axis of the parsed file. If the entry reads its metrics from a file that is
  missing or cannot be parsed, every property of reported numbers may need it. Each
  problem is in `evidence_problems` in the JSON output, whichever claims are
  selected.

[Loading errors](guide/spec-file.md#loading-errors) lists the problems that
still stop the whole run. `aratest validate` is the command to check a spec
with: it accepts none of these problems.

### Check an experiment report

With `--results REPORT.json` and exactly one `--claim`, `test` checks that
claim's properties on the cases of an existing experiment report instead of
the reported numbers. A `failed` or `declined` report leaves every property
undecided with the report's reason. A property whose relation needs another
case schema is `no verdict`, and report cases that do not fit the declared
domain exit 2. [Experiments](guide/experiments.md) describes reports and the
agents that write them.

```console
$ aratest test my-ara --results report.json
error: --results needs exactly one --claim
```

### Records

Each violated claim is saved as one check record holding all of the claim's
executed checks. Records go to `.aratest/records/` under the current
directory, or to `--records-dir DIR`, created when missing; `--no-records`
saves nothing. A record file is named by the SHA-256 of the record's
canonical JSON, so the same failure found twice is one file, and claim IDs
never reach a file name. A record that cannot be written is reported on
stderr; the outcomes still stand and the exit code is 3.

A record holds every input of its checks, so `aratest replay` can recheck it
without the ARA, and [`load_record`](reference/records.md) reads it from
Python.

## `aratest replay`

```console
aratest replay PATH... [--format text|json]
```

`replay` rechecks saved records with the installed relations and shows each
recomputed outcome next to the recorded one. It never opens an ARA, builds a
generator, or loads an experiment report.

| Option | Default | Meaning |
|---|---|---|
| `PATH...` | required | Record files, or directories of `*.json` record files. |
| `--format text\|json` | `text` | Print text, or one JSON document. |

A directory contributes its `*.json` files in name order; a symlink in it
must resolve inside the directory. The ARA can be gone:

```console
$ mv my-ara elsewhere/
$ aratest replay .aratest/records
.aratest/records/c84298e48555cd06613a3d49a500564c5aa5d44e304622016d787bb1686d3a3a.json:
  C01 consistency@2: matches
    recorded:   violated (witnesses: [["dataset","C"]])
      refinement: inconsistency
    recomputed: violated (witnesses: [["dataset","C"]])
      refinement: inconsistency
exit code 1
```

`matches` means the recomputed result equals the recorded one; otherwise the
line says `DIFFERS from the record`. The exit code follows the recomputed
outcomes.

A record whose relation is not installed, is installed at another version, or
uses another case schema cannot be replayed: none of its checks run, it is
shown as an error, and the exit code is 3. A relation whose source changed
under the same version still replays, with a warning on stderr and `source
digest drift` on its line. A missing or unreadable path is an error for that
path only; the other inputs still replay:

```console
$ aratest replay missing.json
error: missing.json: no such file or directory
missing.json:
  error: no such file or directory
exit code 3
```

[Concepts](concepts.md#replay-identity) explains replay identity.

## `aratest catalog`

```console
aratest catalog [--kind KIND]
```

`catalog` prints the installed relations and the built-in experiment families
as one JSON document. Each relation has its `kind` and `version`, the JSON
Schema of its domain (`domain_schema`, the fields a spec property takes), its
case schema identity (`case_schema`) and full case JSON Schema
(`case_json_schema`), and `reported_evidence`, whether `aratest test` can
check it on reported numbers. Each family has its ID, version, instruction,
case and parameter schemas, and `compatible_kinds`, the listed relations whose
case model the family produces.

| Option | Default | Meaning |
|---|---|---|
| `--kind KIND` | every relation | Show the domain and cases of only this relation. |

```console
$ aratest catalog --kind consistency
{
  "relations": [
    {
      "kind": "consistency",
      "version": "2",
      "domain_schema": {
        ...
```

An unknown `--kind` exits 2 (`error: no installed relation for kind 'nope'`).
[Relations](guide/relations.md) describes every built-in kind.

## `aratest evidence`

```console
aratest evidence PATH [--spec SPEC]
```

`evidence` shows how aratest reads evidence, without deciding anything. Use
it to find the metric and coordinate names a property's selectors can use.

| Option | Default | Meaning |
|---|---|---|
| `PATH` | required | A Markdown evidence file or an ARA directory. |
| `--spec PATH` | `aratest/spec.yaml` | Read an ARA directory using this spec instead of its default. |

What it prints depends on `PATH`:

- **A Markdown file**: the raw parsed tables, ignoring any spec. Each block
  lists its axes, and each cell its coordinates (`at`), `raw` text, `value`,
  `std`, `approximate`, `displayed_decimals`, `count`, `best_average`, and
  source `line` and `column`.
- **An ARA directory with a spec** (its own or `--spec`): the spec's evidence
  map and labels, the `measurements` they produce (and exact `counts` for
  entries with `include_counts`), and the number of skipped cells per file.
- **An ARA directory without a spec**: the raw parsed tables of every Markdown
  file directly under `evidence/tables`, `evidence/figures` and
  `evidence/results`.

```console
$ aratest evidence my-ara
{
  "source": "my-ara",
  "tables": [],
  "evidence": {
    "evidence/tables/results.md": {
      "metric": {
        "name": "accuracy"
      },
      ...
  "measurements": {
    "measurements": [
      {
        "metric": "accuracy",
        "at": {
          "method": "Ours",
          "dataset": "A"
        },
        "value": 80.1,
        "precision": 0.1,
        "approximate": false,
        "spread": null,
        "source": {
          "kind": "table",
          "path": "evidence/tables/results.md",
          "line": 5,
          "raw": "80.1"
        }
      },
      ...
```

A malformed file is an error (exit 2), not an empty result, and so is
`--spec` with a Markdown file.

## `aratest validate`

```console
aratest validate ARA_DIR [--spec SPEC]
```

`validate` loads the spec and binds every property against the ARA, without
generating cases or deciding anything. It also checks each family binding's
ID, version and parameters, and lists the zero-based indices of the claim's
properties whose case model the family produces (`compatible_properties`) and
that also bind (`bindable_properties`). A family with no compatible, bindable
property is an error.

| Option | Default | Meaning |
|---|---|---|
| `ARA_DIR` | required | The ARA whose spec should bind. |
| `--spec PATH` | `aratest/spec.yaml` | Read this spec instead of `aratest/spec.yaml`. |

The output has `valid`, `property_count`, `property_problems` (the claim,
property index, kind, reason and detail of each property that does not bind),
`families`, `undeclared_claims` and `skipped_cells`. Undeclared claims and
skipped cells do not make a spec invalid, and a spec with no properties is
valid, though it tests nothing. Without `--spec`, `aratest/spec.yaml` must
exist. Here `candidate.yaml` names a baseline the table does not have:

```console
$ aratest validate my-ara --spec candidate.yaml
{
  "ara": "my-ara",
  "source_format_version": 7,
  "valid": false,
  "property_count": 1,
  "property_problems": [
    {
      "claim_id": "C01",
      "property_index": 0,
      "kind": "consistency",
      "reason": "missing_evidence",
      "detail": "baseline of metric 'accuracy' at {'method': 'Baseline', 'dataset': 'A'}: no measurement; ..."
    }
  ],
  "families": [],
  ...
}
```

`validate` exits 0 when the spec is valid and 2 when it is not. A spec that
cannot be loaded at all is reported on stderr and also exits 2:

```console
$ aratest validate my-ara --spec v6.yaml
error: 1 spec problem(s):
- unsupported_version: v6.yaml: format_version 6 is not 7
```

## Output formats

`test` and `replay` print a report for people by default (`--format text`).
Its layout may change between releases; do not parse it.

`--format json` prints one JSON document on stdout instead: the
`TestOutput` or `ReplayOutput` model, with a `format_version` (currently
`"1"`), every outcome with its witnesses, refinement and statistic as
structured fields, and the `exit_code`. `test` prints the document also when it
exits with code 2 because of [an invalid declaration or evidence
entry](#invalid-declarations-and-evidence-entries); when it can check nothing,
stdout is empty. New fields can be added without a new `format_version`.

```console
$ aratest test my-ara --format json --no-records
{
  "format_version": "1",
  "ara": "my-ara",
  "results": null,
  "claims": [
    {
      "claim_id": "C01",
      "standing": "violated",
      "properties": [
        {
          "kind": "consistency",
          "version": "2",
          "outcome": {
            "tag": "violated",
            "witnesses": [
              {
                "case_id": "[[\"dataset\",\"C\"]]",
                "detail": "60.0 gt 72.0"
              }
            ]
          },
          ...
  "exit_code": 1
}
```

`catalog`, `evidence` and `validate` always print JSON and take no `--format`.
In every command, warnings and errors go to stderr.

## Exit codes

`test` and `replay` share one table. A violation wins over an undecided
property, which wins over a pass. Codes 2 and 3 win over all of them, so read
the output for the verdicts of the claims that were checked.

| Code | Meaning |
|---:|---|
| 0 | Every checked property holds. |
| 1 | At least one property is violated. |
| 2 | Bad arguments or invalid input files: an unreadable or invalid spec (the claims it does not affect are still checked), an unknown `--claim`, `--results` without exactly one `--claim`, an unreadable report, or report cases that do not fit the declaration. |
| 3 | A replay-compatibility error, a record that cannot be written or read, a relation or plugin that cannot be loaded, or an internal error. |
| 4 | Nothing is violated, but some property is inconclusive or has no verdict, or the report was `failed` or `declined`. |
| 5 | No declared property or replay check was selected. |

A declared property that cannot run is undecided (4), not absent. An ARA
without `aratest/spec.yaml`, or a run whose selected claims declare nothing,
exits 5.

`catalog`, `evidence` and `validate` exit 0 on success, 2 for invalid inputs
(and, for `validate`, an invalid spec), and 3 when an installed relation or
family cannot be loaded.

## Plugin commands

An installed distribution can add a top-level `aratest` command; as soon as
it is installed, `aratest --help` lists the command as "Provided by
`<distribution>`." beside the built-in ones. [Add a
command](extending.md#add-a-command) shows how to write and register one, and
[Discovery, precedence, and collisions](extending.md#discovery-precedence-and-collisions)
gives the naming rules and what happens on a collision.

The `dissclaimer` plugin provides `aratest continuous`; see
[continuous testing](dissclaimer/continuous.md). Without the plugin the
command fails with an install hint and exit code 2:

```console
$ aratest continuous
Usage: aratest [OPTIONS] COMMAND [ARGS]...
Try 'aratest --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'continuous'. It is provided by the 'dissclaimer' plugin;    │
│ install it with `pip install dissclaimer`.                                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```
