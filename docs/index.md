# aratest

`aratest` checks the claims of an
[Agent-Native Research Artifact](https://github.com/ARA-Labs/Agent-Native-Research-Artifact)
(ARA). You declare, for each claim, the properties that must be true if the
claim is: "Ours beats Baseline on every benchmark", "the accuracy drop stays
under one point", "changing the seed leaves the result within a band".
`aratest` then checks each property against the numbers the ARA reports and,
when an experiment agent supplies them, against fresh experiment results. It is
property-based testing for research claims: a property holds, is violated with
a witness that names the failing case, or stays undecided, and every violation
is saved as a record you can replay later without the ARA.

## Install

`aratest` needs Python 3.12.

```console
$ pip install "git+https://github.com/ARA-Labs/aratest.git@v0.1.3"
```

The packages are not on PyPI.

The optional [`dissclaimer`](dissclaimer/index.md) plugin adds an experiment
agent and continuous testing:

```console
$ pip install \
    "git+https://github.com/ARA-Labs/aratest.git@v0.1.3" \
    "git+https://github.com/ARA-Labs/aratest.git@v0.1.3#subdirectory=plugins/dissclaimer"
```

## A minimal example

An ARA is a directory. This one has a claim in `my-ara/logic/claims.md`:

```markdown
## C01: Ours beats the baseline
- **Statement**: Ours is more accurate than Baseline on every benchmark.
- **Status**: supported
- **Falsification criteria**: Baseline matches or beats Ours on some benchmark.
- **Proof**: [E01]
- **Tags**: comparison
```

the table it rests on in `my-ara/evidence/tables/accuracy.md`:

```markdown
| Method | CIFAR-10 | CIFAR-100 | SVHN |
|---|---|---|---|
| Ours | 94.1 | 76.3 | 95.1 |
| Baseline | 92.8 | 74.0 | 95.9 |
```

and `my-ara/aratest/spec.yaml`, which says how to read the table and declares
one property for the claim: Ours has a greater accuracy than Baseline at every
benchmark.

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

The table contradicts the claim on SVHN, and `aratest test` says so:

```console
$ aratest test my-ara
ARA: my-ara

C01: violated
  consistency@2: violated (witnesses: [["benchmark","SVHN"]])
    refinement: inconsistency
    note: 2 of 3 in-scope values pass (min_pass=all); hard fails at benchmark in [SVHN]
  record: .aratest/records/75b492966d92696af181f73c1bed4fc8660a6e48141546b7860131690fa015bb.json

0 hold, 1 violated, 0 undecided; exit code 1
```

[Getting started](getting-started.md) builds this ARA step by step.

## Where next

- [Getting started](getting-started.md): build an ARA, check it, break a claim, and replay the record.
- [Concepts](concepts.md): claims, declarations, relations, cases, outcomes, records, and replay.
- Guides:
    - [The claims file](guide/claims-file.md): the `logic/claims.md` format.
    - [The spec file](guide/spec-file.md): the `aratest/spec.yaml` reference.
    - [Relations and families](guide/relations.md): the built-in relations and experiment families.
    - [Numeric and count constraints](guide/numeric-constraints.md): bounds and exact counts over reported numbers.
    - [Reference agreement](guide/reference-agreement.md): checking saved outputs against a reference.
    - [Experiments](guide/experiments.md): experiment requests, reports, and `aratest test --results`.
- [Command line](cli.md): every command, option, output format, and exit code.
- [Extending aratest](extending.md): your own relations, artifacts, families, agents, and commands.
- [dissclaimer](dissclaimer/index.md): the experiment agent and [continuous testing](dissclaimer/continuous.md).
- [API reference](reference/index.md): the public Python API.
