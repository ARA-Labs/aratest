# Getting started

This tutorial builds a small ARA by hand, declares one property for its claim,
and checks it with `aratest`. You then break the claim on purpose, look at the
record `aratest` saves, and replay it.

## Install

`aratest` needs Python 3.12.

```console
$ pip install "git+https://github.com/ARA-Labs/aratest.git@v0.1.3"
```

The package is not on PyPI.

## Create a minimal ARA

An ARA is a directory. `aratest` reads three parts of it:

```text
my-ara/
  logic/claims.md                 the claims
  evidence/tables/accuracy.md     the numbers the ARA reports
  aratest/spec.yaml               how to read the numbers, and which properties test each claim
```

Create the directories:

```console
$ mkdir -p my-ara/logic my-ara/evidence/tables my-ara/aratest
```

### The claim

Write `my-ara/logic/claims.md`. Each claim is a `## C{NN}: title` heading
followed by its fields ([the claims file](guide/claims-file.md) lists them all):

```markdown
# Claims

## C01: Ours beats the baseline
- **Statement**: Ours is more accurate than Baseline on every benchmark.
- **Status**: supported
- **Falsification criteria**: Baseline matches or beats Ours on some benchmark.
- **Proof**: [E01]
- **Tags**: comparison
```

### The evidence table

Write `my-ara/evidence/tables/accuracy.md`, the table the claim rests on:

```markdown
# Accuracy

| Method | CIFAR-10 | CIFAR-100 | SVHN |
|---|---|---|---|
| Ours | 94.1 | 76.3 | 96.2 |
| Baseline | 92.8 | 74.0 | 95.9 |
```

## Inspect the evidence

Before you write a spec, see how `aratest` parses the table. `aratest evidence`
prints JSON and never evaluates anything:

```console
$ aratest evidence my-ara/evidence/tables/accuracy.md
{
  "source": "my-ara/evidence/tables/accuracy.md",
  "tables": [
    {
      "path": "accuracy.md",
      "blocks": [
        {
          "axes": [
            "Method",
            "column"
          ],
          "cells": [
            {
              "at": {
                "Method": "Baseline",
                "column": "CIFAR-10"
              },
              "raw": "92.8",
              "value": 92.8,
...
```

The table has two axes: `Method`, the header of the first column, and `column`,
which stands for the other column headers. Every number is a cell at one `Method` and one `column`.

## Pick a relation

A property is checked by a *relation*: the code that decides one kind of claim.
"Ours beats Baseline on every benchmark" is a `consistency` claim. `aratest
catalog` lists every installed relation with the JSON Schema of its domain,
the keys a property must give:

```console
$ aratest catalog --kind consistency
{
  "relations": [
    {
      "kind": "consistency",
      "version": "2",
      "domain_schema": {
...
        "required": [
          "metric",
          "over",
          "in_scope",
          "treatment",
          "baseline",
          "comparator"
        ],
...
      "reported_evidence": true
    }
  ],
...
```

`"reported_evidence": true` means `aratest test` can build this relation's
cases from the numbers the ARA reports. [Relations and families](guide/relations.md)
describes every relation in the catalog.

## Write the spec

Write `my-ara/aratest/spec.yaml`:

```yaml
format_version: 7
evidence:
  evidence/tables/accuracy.md:
    metric: {name: accuracy}
    axes: {Method: method, column: benchmark}
claims:
  - claim_id: C01
    properties:
      - kind: consistency
        metric: accuracy
        comparator: gt
        treatment: {method: Ours}
        baseline: {method: Baseline}
        over: benchmark
        in_scope: [CIFAR-10, CIFAR-100, SVHN]
```

The `evidence` map says how to read the table: its numbers are the metric
`accuracy`, the `Method` axis is renamed `method`, and the column headers become
the axis `benchmark`. The property says that at every in-scope `benchmark`, the
`accuracy` of `method: Ours` is greater than (`gt`) that of
`method: Baseline`. [The spec file](guide/spec-file.md) is the full reference.

## Validate the spec

`aratest validate` loads the spec and binds every property without checking
anything:

```console
$ aratest validate my-ara
{
  "ara": "my-ara",
  "source_format_version": 7,
  "valid": true,
  "property_count": 1,
  "property_problems": [],
  "families": [],
  "undeclared_claims": [],
  "skipped_cells": [
    {
      "path": "evidence/tables/accuracy.md",
      "count": 0
    }
  ]
}
```

With a spec in place, `aratest evidence my-ara` prints the measurements the
evidence map produces instead of the raw table: each number with its metric,
its canonical coordinates (`method`, `benchmark`), and its printed precision.

## Run the check

```console
$ aratest test my-ara
ARA: my-ara

C01: holds
  consistency@2: holds
    refinement: holds
    note: 3 of 3 in-scope values pass (min_pass=all)

1 hold, 0 violated, 0 undecided; exit code 0
```

`consistency@2` is the relation kind and its version. A claim holds only when
every one of its properties holds. For scripts, `--format json` prints one JSON
document instead:

```console
$ aratest test my-ara --format json
{
  "format_version": "1",
  "ara": "my-ara",
  "results": null,
  "claims": [
    {
      "claim_id": "C01",
      "standing": "holds",
      "properties": [
        {
          "kind": "consistency",
          "version": "2",
          "outcome": {
            "tag": "holds"
          },
...
  "exit_code": 0
}
```

## Break the claim

Change the `Ours` SVHN accuracy from `96.2` to `95.1`, below the baseline:

```markdown
| Ours | 94.1 | 76.3 | 95.1 |
```

Run the check again:

```console
$ aratest test my-ara
ARA: my-ara

C01: violated
  consistency@2: violated (witnesses: [["benchmark","SVHN"]])
    refinement: inconsistency
    note: 2 of 3 in-scope values pass (min_pass=all); hard fails at benchmark in [SVHN]
  record: .aratest/records/b8d50f45d99e0fabaeb01becb2ad63743f0cebe0d7d182dd65458a4873c38230.json

0 hold, 1 violated, 0 undecided; exit code 1
```

The witness names the case that failed, benchmark `SVHN`; in the JSON output
it carries the failed comparison, `"95.1 gt 95.9"`. The command exits 1.
[The CLI reference](cli.md#exit-codes) lists every exit code.

!!! note "Differences inside the printed precision"
    A reported number is only as exact as it is printed. If `Ours` scored
    `95.9` on SVHN, a tie with the baseline, the property would be
    `inconclusive`, the claim `undecided`, and the exit code 4:

    ```text
    C01: undecided
      consistency@2: inconclusive
        refinement: inconclusive
        note: 2 of 3 in-scope values pass (min_pass=all); within noise, approximate, or unobserved at benchmark in [SVHN]
    ```

## The saved record

For each violated claim, `aratest test` saves a check record under
`.aratest/records/` in the current directory (`--records-dir` picks another
place, `--no-records` saves nothing). The file is named by the SHA-256 of its
contents. It holds everything needed to recheck the property: the declaration,
the relation's kind, version, and source digest, the claim statement and the
six measurements it read, the cases, and the outcome.

## Replay the record

`aratest replay` rechecks records with the installed relations. It never opens
the ARA, so moving the ARA away changes nothing:

```console
$ mkdir elsewhere && mv my-ara elsewhere/
$ aratest replay .aratest/records
.aratest/records/b8d50f45d99e0fabaeb01becb2ad63743f0cebe0d7d182dd65458a4873c38230.json:
  C01 consistency@2: matches
    recorded:   violated (witnesses: [["benchmark","SVHN"]])
      refinement: inconsistency
    recomputed: violated (witnesses: [["benchmark","SVHN"]])
      refinement: inconsistency
exit code 1
```

Replay exits with the code of the recomputed outcomes, so a reproduced
violation exits 1. Send the record file to someone else and they can replay it
with only `aratest` installed.

## The same check in Python

`aratest test` is a thin loop over the library. This script does the same
thing for the broken ARA:

```python
from pathlib import Path

from aratest import RelationRegistry, Violated, bind, check, replay
from aratest.ara import AraArtifact
from aratest.generators import ReportedEvidence

artifact = AraArtifact.load(Path("my-ara"))
for declaration in artifact.declarations():
    bound = bind(declaration, artifact)
    batch = ReportedEvidence(declaration, artifact).generate()
    result = check(bound, batch)
    print(declaration.claim_id, declaration.kind, type(result.outcome).__name__)
    if isinstance(result.outcome, Violated):
        for witness in result.outcome.witnesses:
            print("  witness:", witness.case_id, witness.detail)
    report = replay(result.record, relations=RelationRegistry.default())
    print("  replay mismatches:", len(report.mismatched))
```

```console
$ python check_ara.py
C01 consistency Violated
  witness: [["benchmark","SVHN"]] 95.1 gt 95.9
  replay mismatches: 0
```

[`AraArtifact.load`](reference/ara.md) reads the claims, the spec, and the
mapped evidence once. [`bind`](reference/aratest.md) routes each declaration to
its relation and snapshots what the relation reads from the artifact.
[`ReportedEvidence`](reference/generators.md) builds one case per in-scope
benchmark from the reported numbers, and [`check`](reference/aratest.md)
decides the property and returns a result with its record.

## Where next

- [Concepts](concepts.md): declarations, relations, cases, outcomes, records, and replay.
- [The spec file](guide/spec-file.md) and [the claims file](guide/claims-file.md): the input formats.
- [Relations and families](guide/relations.md): every built-in relation and what it decides.
- [Numeric and count constraints](guide/numeric-constraints.md): bounds and exact counts over reported numbers.
- [Experiments](guide/experiments.md): checking claims on fresh experiment results.
- [The CLI reference](cli.md): every command and option.
