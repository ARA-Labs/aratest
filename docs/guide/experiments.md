# Experiments

The generative relations (`invariant`, `monotonic`, `threshold`,
`differential`, `equivalence`) decide a claim from runs that an experiment
produced, not from numbers the paper printed. aratest does not run
experiments itself. It defines what an experiment is asked to do and the
file the result must come back in; an **agent** does the work in between.

An **experiment family** describes one kind of experiment, and a claim's
entry in `spec.yaml` binds a family with its parameters. `experiment_request`
turns the binding into an **experiment request**, an **agent** runs it and
writes an **experiment report**, and `aratest test --results` (or
`load_cases` and `check`) checks the claim's properties on the report's
cases. A report holds measurements only, never a verdict: the relation
decides.

## Experiment families

A family ([`ExperimentFamily`](../reference/experiments.md)) has an ID, a
version, an instruction for the agent, a parameters model that validates a
binding's `params`, and the case model its reports hold. aratest ships four,
all at version `"1"`, installed under the `aratest.families` entry-point
group:

| Family | What the agent does | Case model | Relations that read its cases |
|---|---|---|---|
| `seed_resampling` | reruns the claimed configuration under other random seeds | `RunBatch` | `invariant`, `monotonic` |
| `order_permutation` | presents the same rows in permuted orders | `RunBatch` | `invariant`, `monotonic` |
| `null_calibration` | runs a hypothesis test under an imposed null, beside positive controls | `NullBatch` | `threshold` |
| `config_substitution` | substitutes one configuration value on matched units | `RunPair` | `differential`, `equivalence` |

The last column lists the relations whose case model matches.
`order_permutation` is meant for order invariance; pairing it with
`monotonic` needs a scientific reason. The parameters of each family are
described in [the relation catalog](relations.md#experiment-families). `aratest catalog` prints
every family with its instruction and its parameter and case schemas.

A claim binds a family under `families` in `aratest/spec.yaml` (see
[the spec file](spec-file.md)). This spec declares a `differential` property
for claim `C01` and binds `config_substitution` to produce its cases:

```yaml
format_version: 7
evidence: {}
claims:
  - claim_id: C01
    properties:
      - kind: differential
        metric: accuracy
        factor: optimizer
        baseline_value: sgd
        substituted_value: adam
        direction: increase
        min_effect: 0.05
    families:
      - family_id: config_substitution
        version: "1"
        params:
          metric: accuracy
          factor: optimizer
          baseline: sgd
          substituted: adam
          n_units: 2
```

`aratest validate` checks each binding: that the family is installed at that
version, that its parameters validate, and which of the claim's properties
can read its cases (`compatible_properties` and `bindable_properties` in its
JSON output).

## Experiment requests

[`experiment_request(family, binding, ara_path=..., output_path=...)`](../reference/experiments.md)
validates the binding's parameters and builds an `ExperimentRequest`:

| Field | Content |
|---|---|
| `task` | the family's instruction, its ID and version, the validated parameters as JSON, and where to write the report |
| `ara_path` | the ARA the experiment runs on |
| `output_schema` | the JSON Schema of the report, from `report_schema(family.case_model)` |
| `output_path` | where the agent must write the report |

It raises `FamilyBindingMismatch` when the binding names another family or
version, and `FamilyParamsInvalid` when the parameters do not validate.

## Experiment reports

The agent and aratest meet at one file: an
[`ExperimentReport`](../reference/experiments.md), strict UTF-8 JSON with
`format_version` `"1"`. Here is a complete report with one `RunPair` case of
two matched seeds:

```json
{
  "format_version": "1",
  "status": "complete",
  "batch": {
    "schema_ref": {"id": "aratest.run-pair", "version": "1"},
    "cases": [
      {
        "case_id": "optimizer-swap",
        "value": {
          "metric": "accuracy",
          "factor": "optimizer",
          "baseline_value": "sgd",
          "substituted_value": "adam",
          "pairs": [
            {
              "unit": 0,
              "baseline": {"run_id": "sgd-0", "unit": 0, "setting": {"optimizer": "sgd"}, "value": 0.75},
              "substituted": {"run_id": "adam-0", "unit": 0, "setting": {"optimizer": "adam"}, "value": 0.8125}
            },
            {
              "unit": 1,
              "baseline": {"run_id": "sgd-1", "unit": 1, "setting": {"optimizer": "sgd"}, "value": 0.8125},
              "substituted": {"run_id": "adam-1", "unit": 1, "setting": {"optimizer": "adam"}, "value": 0.875}
            }
          ]
        }
      }
    ],
    "coverage": {"expected": 1, "obtained": 1, "complete": true}
  },
  "supporting_files": [{"path": "logs/run.log", "description": "training log"}]
}
```

| Field | Content |
|---|---|
| `format_version` | the string `"1"` |
| `status` | `complete`, `incomplete`, `failed`, or `declined` |
| `reason` | `{"code": ..., "detail": ...}`; `detail` is nonblank prose for a person |
| `batch` | a case batch: `schema_ref`, `cases` (each a `case_id` and a `value`), and `coverage` (see [cases and coverage](../concepts.md#cases-and-coverage)) |
| `supporting_files` | logs, diffs, plans for a person to inspect: a relative `path` beneath the report's directory, an optional `description` and `sha256` |

The `status` decides what else the report may hold:

| Status | Reason codes | Batch |
|---|---|---|
| `complete` | none | required, with complete coverage |
| `incomplete` | `budget_exhausted`, `gave_up`, `environment_unbuildable`, `baseline_not_reproduced` | required, with incomplete coverage and at least one case |
| `failed` | `environment_unbuildable`, `baseline_not_reproduced`, `budget_exhausted`, `gave_up` | optional, with incomplete coverage |
| `declined` | `not_admitted`, `exceeds_compute` | none |

`complete` means generation finished, not that the claim holds. A
`complete` report may hold an empty batch, which checks to `NoVerdict` with
reason `no_cases`. A report that breaks the table is malformed.

`report_schema(case_model)` states the same table as JSON Schema `oneOf`
branches, so an agent can validate a draft before publishing it. The reader
also enforces what JSON Schema cannot: no repeated object keys, no NaN or
infinity, unique case IDs, and a case count equal to `coverage.obtained`.
Supporting files are never opened by the reader and are never replay inputs.

## Agents

An agent is anything that satisfies the
[`ExperimentAgent`](../reference/experiments.md) protocol: a
`run(request) -> Path` method. The agent receives one `ExperimentRequest`.
It must:

- write the report described by `request.output_schema` to
  `request.output_path`, without replacing anything already there
  (`write_report_atomically` does this, and never leaves a partial file);
- return that same path, which is the signal that it finished;
- report a failed or declined experiment through the report's `status` and
  `reason`, and raise only when it cannot write any report.

The model, provider, runtime, and budget are given when the agent is
constructed, never through `run`. An installed agent registers an
`AgentFactory` (a callable that takes a configuration mapping, validates it,
and returns an agent, raising before anything runs) under the
`aratest.agents` entry-point group, and `AgentRegistry`
finds it by name. The core `aratest` commands never run agents.

The `openhands` agent, which plans and runs experiments with a language
model, is part of the [dissclaimer plugin](../dissclaimer/index.md), whose
[`aratest continuous`](../dissclaimer/continuous.md) command runs agents for
you.
To write your own agent, see [extending aratest](../extending.md).

The output path must be fresh: absolute and normalized, in an existing
directory (not a symlink) that you own and that your group and others cannot
write to, with nothing at the path yet. `require_fresh_output` checks this
and raises `OutputPathRejected` or `OutputPathOccupied`.

[`AgentGenerator`](../reference/experiments.md) wraps one agent and one
request as a `Generator`. Its `generate()` runs the agent once, checks that
it returned the requested path with a regular file there, and reads the
report with `load_cases`, so a `failed` or `declined` report raises
`GenerationStopped` and an `incomplete` one gives a batch that `check` turns
into `NoVerdict`. A second call raises `GenerationAlreadyAttempted`:
a retry needs a new request in a fresh directory. `ScriptedAgent` is an agent
that publishes a report you already hold, which is useful for feeding
measurements from your own code through the same contract:

```python
from pathlib import Path
from tempfile import mkdtemp

from aratest import bind, check
from aratest.ara import AraArtifact
from aratest.catalog.cases import RunPair
from aratest.experiments import (
    AgentGenerator,
    FamilyRegistry,
    ScriptedAgent,
    experiment_request,
    read_report,
)

ara_dir = Path("my-ara").resolve()
artifact = AraArtifact.load(ara_dir)
(family_binding,) = artifact.family_bindings("C01")
family = FamilyRegistry.default().get(family_binding.family_id, family_binding.version)

run_dir = Path(mkdtemp())  # a fresh, private directory for this one attempt
request = experiment_request(
    family, family_binding, ara_path=ara_dir, output_path=run_dir / "report.json"
)
agent = ScriptedAgent(read_report(Path("report.json")))
batch = AgentGenerator(agent, request, case_model=RunPair).generate()

(declaration,) = artifact.declarations()
print(check(bind(declaration, artifact, case_model=RunPair), batch).outcome)
```

```text
tag='holds'
```

## Check a saved report

`aratest test DIR --results REPORT.json --claim ID` checks the properties of
one claim on the cases of an existing report, instead of on the numbers the
ARA reports. `--results` needs exactly one `--claim`. With the spec and
report above saved as `my-ara/aratest/spec.yaml` and `report.json`, and a
`my-ara/logic/claims.md` that states claim `C01` (see
[the claims file](claims-file.md)):

```console
$ aratest test my-ara --claim C01 --results report.json
ARA: my-ara
results: report.json

C01: holds
  differential@1: holds
    statistic: 0.0625
    note: substituting optimizer='adam' for 'sgd' changes accuracy by 0.0625 on average over 2 pairs; expected a increase of at least 0.05

1 hold, 0 violated, 0 undecided; exit code 0
```

Without `--results`, the same property gets `NoVerdict` with reason
`missing_evidence` ("not checked on reported evidence: kind 'differential'
needs aratest.run-pair@1 cases from an experiment"), because a generative
relation cannot read reported numbers.

A report that did not finish leaves the claim undecided. An `incomplete`
report's cases reach the check gate, which withholds a verdict; the report's
reason code is added to the coverage reasons. Here `incomplete.json` is the
report above with `"status": "incomplete"`, the reason
`{"code": "budget_exhausted", "detail": "stopped after the first seed pair"}`,
and the coverage
`{"expected": 2, "obtained": 1, "complete": false, "reasons": ["one optimizer swap was not run"]}`:

```console
$ aratest test my-ara --claim C01 --results incomplete.json
ARA: my-ara
results: incomplete.json

C01: undecided
  differential@1: no verdict (incomplete_coverage): one optimizer swap was not run; budget_exhausted

0 hold, 0 violated, 1 undecided; exit code 4
```

A `failed` or `declined` report is shown as a generation-stage `NoVerdict`
whose reason is the report's reason code, except that `budget_exhausted`
is shown as `gave_up`:

```console
$ cat declined.json
{
  "format_version": "1",
  "status": "declined",
  "reason": {"code": "exceeds_compute", "detail": "each training run needs 8 GPUs for two days"}
}
$ aratest test my-ara --claim C01 --results declined.json
ARA: my-ara
results: declined.json

C01: undecided
  differential: no verdict (exceeds_compute): each training run needs 8 GPUs for two days

0 hold, 0 violated, 1 undecided; exit code 4
```

A property whose case schema differs from the report's gets `NoVerdict` with
reason `missing_evidence` ("not applicable"). A missing or malformed report
is a usage error (exit code 2). As with any `aratest test` run, the checks of
a violated claim are saved as a record under `.aratest/records/` unless you
pass `--no-records`; the exit codes and options are in [the CLI](../cli.md#aratest-test).

!!! warning "Exact arithmetic on JSON numbers"
    The generative relations compute exactly on the binary floating-point
    values the report holds. A difference that looks like exactly `0.05` in
    decimal can fall just short of it: with seed pairs `0.81 → 0.87` and
    `0.80 → 0.84`, `differential` computes a mean difference of
    `0.04999999999999993` and reports the property `min_effect: 0.05` as
    violated. Leave a margin in `min_effect` rather than placing it exactly
    at the effect you expect.

## Read reports from Python

[`read_report(path)`](../reference/experiments.md) validates the file and
returns the `ExperimentReport`, with case values left as JSON data.
[`load_cases(path, case_model)`](../reference/experiments.md) also types the
cases and returns a `CaseBatch`:

- a `complete` report becomes its batch;
- an `incomplete` report becomes its partial batch, with the reason code
  added to the coverage reasons, so `check` withholds a verdict;
- a `failed` or `declined` report raises `GenerationStopped`, whose `outcome`
  holds the status, the reason, and any partial cases a failed report kept.

```python
from pathlib import Path

from aratest.catalog.cases import RunPair
from aratest.experiments import GenerationStopped, load_cases, read_report

report = read_report(Path("report.json"))
print(report.status, [ref.path for ref in report.supporting_files])

batch = load_cases(Path("report.json"), RunPair)
print([case.case_id for case in batch.cases], batch.coverage.complete)

partial = load_cases(Path("incomplete.json"), RunPair)
print(partial.coverage.reasons)

try:
    load_cases(Path("declined.json"), RunPair)
except GenerationStopped as stopped:
    print(stopped.outcome.reason.as_no_verdict())
```

```text
complete ['logs/run.log']
['optimizer-swap'] True
('one optimizer swap was not run', 'budget_exhausted')
tag='no_verdict' reason='exceeds_compute' detail='each training run needs 8 GPUs for two days'
```

Pass the batch to `check` with a claim bound for the same case model, as in
the agent example above. A file that cannot be used raises a subclass of
`ResultFileError`:

| Error | When |
|---|---|
| `ReportMissing` | there is no regular file at the path |
| `ReportMalformed` | the file is not strict UTF-8 JSON, or it is not a valid report (for example, it breaks the status table) |
| `ReportSchemaMismatch` | the format version is not `"1"`, the batch names another case schema, or a case does not validate as the case model (`case_id` names it) |

`GenerationStopped` is not a `ResultFileError`: the file is valid, and its
reason is the result.
