# Concepts

This page explains the model behind every result aratest prints: what a
property is, how it is bound to an artifact, where cases come from, when
aratest refuses to give a verdict, and how a saved check is replayed.

```mermaid
flowchart LR
    decl[Declaration] --> bind
    art[Artifact] --> bind
    bind --> bound[BoundClaim]
    gen[Generator or experiment report] --> batch[CaseBatch]
    bound --> check
    batch --> check
    check --> result[ClaimResult]
    result --> record[CheckRecord]
    record --> replay
```

1. A **declaration** says which relation tests a claim, and with which operands.
2. [`bind`](reference/aratest.md) routes the declaration to its **relation**
   and snapshots everything the relation needs from the artifact.
3. Something produces a **case batch**: the numbers the artifact reports, an
   experiment report, or your own code.
4. [`check`](reference/aratest.md) gates the batch, lets the relation observe
   every case, and returns an **outcome** inside a `ClaimResult`.
5. The result carries a **check record** that [`replay`](reference/aratest.md)
   reruns later, without the artifact or whatever produced the cases.

The examples on this page build on each other. They use an
`InMemoryArtifact`, so they need no ARA directory.

```python
from aratest import CaseBatch, Declaration, InMemoryArtifact, bind, check
from aratest.catalog.cases import Run, RunPair, UnitPair

artifact = InMemoryArtifact.of_claims({"C01": "Adam beats SGD by at least an eighth."})
declaration = Declaration(
    claim_id="C01",
    kind="differential",
    domain={
        "metric": "accuracy",
        "factor": "optimizer",
        "baseline_value": "sgd",
        "substituted_value": "adam",
        "direction": "increase",
        "min_effect": 0.125,
    },
)


def seed(unit: int, sgd: float, adam: float) -> RunPair:
    """One matched pair of runs: the same seed with each optimizer."""
    return RunPair(
        metric="accuracy",
        factor="optimizer",
        baseline_value="sgd",
        substituted_value="adam",
        pairs=(
            UnitPair(
                unit=unit,
                baseline=Run(
                    run_id=f"sgd-{unit}", unit=unit, setting={"optimizer": "sgd"}, value=sgd
                ),
                substituted=Run(
                    run_id=f"adam-{unit}", unit=unit, setting={"optimizer": "adam"}, value=adam
                ),
            ),
        ),
    )


bound = bind(declaration, artifact)
result = check(bound, CaseBatch.of(RunPair, {"seed-0": seed(0, 0.5, 0.5625)}))
print(result.outcome)
print(result.statistic)
```

```text
tag='violated' witnesses=(Witness(case_id='seed-0', detail='mean difference 0.0625; expected a increase of at least 0.125'),)
0.0625
```

Adam is better by 1/16, not 1/8, so the property is violated, and the case
`seed-0` is the witness.

## Claims and properties

A **claim** is one assertion of an artifact, addressed by an opaque
`claim_id` such as `C01`. In an ARA, claims live in `logic/claims.md` (see
[the claims file](guide/claims-file.md)).

A **property** is one testable statement about a claim. In code it is a
[`Declaration`](reference/aratest.md): the `claim_id`, the relation `kind`,
the `domain` (the relation's operands, held as plain JSON data until
binding), and an optional `provenance`. In an ARA the declarations live in
`aratest/spec.yaml`, one flat mapping per property: the `kind` key plus the
domain keys (see [the spec file](guide/spec-file.md)). A claim can have
several properties, and it holds only when every one of them holds.

## Relations

A **relation** is the versioned code that decides one kind of property. Its
`kind` is the name a declaration uses, and its `version` is its replay
contract. It has a domain model, which validates a declaration's operands,
and a case model, the type of one case it reads.

| Group | Cases come from | Kinds |
|---|---|---|
| Reported | numbers the artifact already reports | `consistency`, `comparative`, `compound_consistency`, `best_baseline_consistency`, `numeric_constraint`, `reported_count` |
| Generative | runs an experiment produced | `invariant`, `monotonic`, `threshold`, `differential`, `equivalence` |

`reference_agreement` checks saved implementation outputs against a
reference (see [reference agreement](guide/reference-agreement.md)). What
each relation decides is in [the relation catalog](guide/relations.md);
`aratest catalog` prints the installed relations with their schemas.

A relation decides in three steps: `observe` reads one case, `fold` decides
from all the observations, and `refine` may label the decision without
changing it. Every built-in relation writes its fold as a commutative monoid
(`empty`, `combine`, `decide`), so the decision does not depend on the order
of the cases or on how they were split into batches (see
[accumulation](#accumulation)). To write your own, see
[extending aratest](extending.md).

## Routing

`bind` looks a kind up in a [`RelationRegistry`](reference/claims.md).
`RelationRegistry.default()` holds the relations installed under the
`aratest.relations` entry-point group; it reads only package metadata and
imports a relation's module only when its kind is routed. A kind routes to
one of three things:

- an installed (or in-code) relation;
- **pending**: a kind aratest names but does not implement yet
  (`generalization`, `round_trip`, `closure`, `algebraic`, `occurrence`,
  `ordering`);
- **unclassified**: any other kind.

A pending or unclassified property cannot be bound and never decides
anything. `RelationRegistry([...])` and `.with_(...)` add relations in code;
neither may replace a kind that is already registered or installed.

## Artifacts

`bind` needs only an [`Artifact`](reference/aratest.md): a `revision` string
and a `claim(claim_id)` method that returns the claim's statement and
conditions. A `MeasuredArtifact` also has `measurements()`, every number the
artifact reports, which reported relations need. A `DeclaringArtifact` also
has `declarations()`, the properties declared for its claims.

[`AraArtifact`](reference/ara.md) reads an ARA directory once, at
`AraArtifact.load(path)`. Its revision is a digest of exactly what was
loaded: the claims file, the spec, and the evidence files the spec maps.
[`InMemoryArtifact`](reference/aratest.md) takes claims, optional reported
measurements, and optional declarations; its revision is `memory:` followed
by a digest of its contents. Both are measured and declaring artifacts.

`AraArtifact.load(path, isolate_problems=True)` loads an ARA whose spec has
invalid claims or evidence entries. Bind each property of it against
`artifact.for_property(declaration)`: that view refuses to give measurements
when an unreadable evidence file could change the property's verdict.

## Binding

[`bind`](reference/aratest.md) routes the declaration's kind, validates the
domain with the relation's domain model, lets the relation resolve what it
needs from the artifact (claim text, measurements), and snapshots the result
into a **binding**, together with the artifact revision and the relation's
identity. It returns a `BoundClaim`. From then on nothing reads the artifact:
`check` and replay work from the binding alone.

When a declaration cannot be bound, `bind` raises:

| Error | When | Carries |
|---|---|---|
| `BindingError` | the kind is pending or unclassified, or the relation finds no evidence for an operand | a `NoVerdict` with reason `pending`, `unclassified`, or `missing_evidence` |
| `DeclarationError` | the domain does not validate against the relation's domain model | the Pydantic error, as the cause |
| `CaseModelMismatch` | you passed `case_model=` and it is not the relation's case model | the expected and supplied models |

```python
from aratest.claims import BindingError

try:
    bind(Declaration(claim_id="C01", kind="round_trip", domain={}), artifact)
except BindingError as err:
    print(err.no_verdict.reason, err.no_verdict.stage)
```

```text
pending binding
```

A reported relation bound against an artifact without `measurements()` also
raises `BindingError` with reason `missing_evidence`. `aratest test` shows
every `BindingError` as a `NoVerdict` for that property.

!!! note "Typed bound claims"
    Without `case_model=`, `bind` returns `BoundClaim[Any]`, because a type
    checker cannot work out the case type from a kind string. Pass
    `case_model=RunPair` to get a `BoundClaim[RunPair]`, and mypy checks
    every batch you pass to `check`. Both forms give equal results.

## Cases and coverage

A [`Case`](reference/aratest.md) is an opaque `case_id` and one value of the
relation's case model. A [`CaseBatch`](reference/aratest.md) holds cases in
order, the case model's `SchemaRef` (a stable schema ID and version), and a
`Coverage`:

| Field | Meaning |
|---|---|
| `expected` | how many cases the producer meant to supply |
| `obtained` | how many cases the batch holds |
| `rejected` | cases the producer made but dropped as unusable |
| `complete` | true exactly when every expected case was obtained and none was rejected |
| `reasons` | why the batch is incomplete; required when `complete` is false |

Cases come from three places:

- **Reported evidence.** `ReportedEvidence` (in
  [`aratest.generators`](reference/generators.md)) builds one case per
  declared position directly from the artifact's measurements, with no
  sampling, and its coverage names every operand that did not resolve. This
  is what `aratest test` checks by default.
- **Experiments.** An agent writes a report, and `load_cases` turns it into a
  batch. See [experiments](guide/experiments.md).
- **Your own code.** `CaseBatch.of(case_model, values)` builds a batch from a
  mapping of case IDs to values, or from an iterable (IDs `case-0`, `case-1`,
  and so on). You can also implement the `Generator` protocol, and combine
  generators of one case model with `one_of` and `frequency`.

`CaseBatch.of` always claims complete coverage: it is your statement that you
supplied every case you meant to. If some are missing, build the `CaseBatch`
yourself with the real `Coverage`.

## The check gate

Before any relation code runs, `check` refuses a batch whose schema is not
the bound case schema (`CaseSchemaMismatch`) or that holds a value of another
type (`CaseModelMismatch`). Then it withholds a verdict, without observing a
single case, when the batch cannot support one:

| Batch | Outcome |
|---|---|
| incomplete, and the producer rejected cases | `NoVerdict`, reason `rejected_case` |
| incomplete otherwise | `NoVerdict`, reason `incomplete_coverage` |
| complete but empty | `NoVerdict`, reason `no_cases` |
| complete and nonempty | the relation decides |

An incomplete batch gets no verdict even when the cases it holds would
violate the property.

```python
from aratest import Case, Coverage

print(check(bound, CaseBatch.of(RunPair, {})).outcome)

partial = CaseBatch[RunPair](
    schema_ref=RunPair.case_schema,
    cases=(Case[RunPair](case_id="seed-0", value=seed(0, 0.5, 0.75)),),
    coverage=Coverage(
        expected=3, obtained=1, complete=False, reasons=("two seeds did not finish",)
    ),
)
print(check(bound, partial).outcome)
```

```text
tag='no_verdict' reason='no_cases' detail=''
tag='no_verdict' reason='incomplete_coverage' detail='two seeds did not finish'
```

## Outcomes

| Outcome | Returned by | Meaning |
|---|---|---|
| `Holds` | the relation | the property holds on every observed case |
| `Violated` | the relation | the property fails; names at least one `Witness` |
| `Inconclusive` | the relation | the cases neither establish nor violate the property |
| `NoVerdict` | aratest only | no verdict was possible; has a typed `reason` and a `stage` |

`Violated` is the only property failure. A **witness** is a case ID plus the
comparison that failed (`detail`), so you can find and recheck the exact
case. A `NoVerdict` is never a pass and never a failure; its reason tells you
which stage failed:

| Stage | Reasons |
|---|---|
| `binding` | `invalid_declaration`, `missing_evidence`, `pending`, `unclassified`, `exploratory` |
| `generation` | `not_admitted`, `environment_unbuildable`, `exceeds_compute`, `baseline_not_reproduced`, `rejected_case`, `gave_up` |
| `check` | `no_cases`, `incomplete_coverage` |

The generation reasons come from experiment reports (see
[experiments](guide/experiments.md)). `rejected_case` counts as a generation
failure even though the check gate reports it, because the producer made the
rejected cases. aratest itself never produces `exploratory`.
`invalid_declaration` comes from [`aratest
test`](cli.md#invalid-declarations-and-evidence-entries), not from `bind`, which
raises `DeclarationError`.

A [`ClaimResult`](reference/aratest.md) also holds the fold's `note`, an
optional finite `statistic` (for `differential`, the mean paired
difference), an optional `refinement`, a `recommendation`, `feedback`, and
the `record`. A **refinement** labels a decided outcome without changing it:
for example, a `Violated` `comparative` property whose scope silently covers
a failing value is labelled `over_claim`. The labels are listed in
[the relation catalog](guide/relations.md).

## Claim standing and status policy

A claim's property outcomes combine into its **standing**
(`claim_standing` in [`aratest.claims`](reference/claims.md)):

- `violated` when any property is `Violated`, whatever the others say;
- `holds` when there is at least one outcome and every one is `Holds`;
- `undecided` otherwise, including when there are no outcomes.

An `Inconclusive` or `NoVerdict` property never lets a claim hold. When one
property's domain is invalid, `aratest test` gives every property of the claim
`NoVerdict`, so the others cannot decide it.
`aratest test` prints one standing per claim and chooses its exit code from
them (see [exit codes](cli.md#exit-codes)).

A [`StatusPolicy`](reference/aratest.md) turns an outcome into a recommended
action on the claim's status, which `check(..., policy=...)` stores in
`result.recommendation`. The default policy:

| Outcome | Action |
|---|---|
| `Holds` or `Inconclusive` | `keep` |
| `Violated` | `review` |
| `NoVerdict` at the binding stage | `fix_declaration` |
| `NoVerdict` at the generation or check stage | `regenerate` |

The default never recommends `refute`: a violation is something for you to
review. Your own policy may set `on_violated="refute"`, for example
`StatusPolicy(policy_id="lab.strict", on_violated="refute")`; setting
`refute` for any other outcome is a validation error.

## Accumulation

[`Accumulator`](reference/claims.md) checks a claim on batches that arrive one
at a time. It applies the same schema check and coverage gate as `check`,
refuses a case ID it has already seen (`DuplicateCase`), and sums the
coverage of every batch. Once any added batch is incomplete, nothing more is
observed and the result is the gate's `NoVerdict`. For complete batches, the
result equals `check` on their concatenation, record included. Each `add`
returns a new accumulator.

```python
from aratest.claims import Accumulator

first = {"seed-0": seed(0, 0.5, 0.75)}
second = {"seed-1": seed(1, 0.5, 0.625)}
acc = Accumulator.start(bound).add(CaseBatch.of(RunPair, first)).add(CaseBatch.of(RunPair, second))
together = check(bound, CaseBatch.of(RunPair, first | second))
print(acc.result().outcome, acc.result().statistic)
print(acc.result() == together)
```

```text
tag='holds' 0.1875
True
```

This works because a relation in monoid form obeys three laws: `empty` is an
identity for `combine`, and `combine` is associative and commutative. Any
split of the cases into batches, in any order, then combines to the same
state and the same decision. For a relation you write, `check_relation_laws`
searches for a counterexample to these laws with Hypothesis and raises
`RelationLawError` naming the broken law. Passing is evidence from generated
examples, not a proof.

## Check records

Every `ClaimResult` carries a [`CheckRecord`](reference/records.md): a
versioned (`format_version` 1), self-contained record of one or more
property checks. Each check holds:

- the bound inputs: the declaration, the relation identity (kind, version,
  source digest), the saved binding (domain, artifact revision, claim text,
  and every measurement the relation read), and the case schema;
- the whole batch, in the order the relation observed it, with its coverage;
- the status policy;
- the original outcome, note, refinement, and statistic.

A record never holds the agent, model, prompt, environment, or execution
trace that produced the cases, so it replays with only aratest installed.
`save_record`, `load_record`, and `merge_records` (several checks of one
claim in one record) are in [`aratest.records`](reference/records.md).
`aratest test` saves each violated claim's checks this way, by default under
`.aratest/records/`.

## Replay

[`replay(record, relations=...)`](reference/aratest.md) reruns `observe`,
`fold`, and `refine` on each saved batch with the saved binding, through the
same evaluator `check` uses, and reports each recomputed result next to the
recorded one. The recorded outcome is used only for comparison. Replay never
opens the artifact, never calls a generator or an agent, and never calls a
relation's `bind`. Nothing in a record makes aratest import a module or read
a file; you supply the trusted relations.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from aratest import RelationRegistry, replay
from aratest.records import load_record, save_record

with TemporaryDirectory() as directory:
    path = Path(directory) / "C01.json"
    save_record(result.record, path)
    record = load_record(path)

report = replay(record, relations=RelationRegistry.default())
entry = report.entries[0]
print(entry.recomputed.outcome == entry.recorded_outcome, entry.matches, entry.drift)
print(len(report.failed), len(report.mismatched))
```

```text
True True False
1 0
```

`failed` lists entries whose recomputed outcome is `Violated`; `mismatched`
lists entries whose recomputed outcome, refinement, or statistic differs from
the recorded one. `aratest replay` does the same for record files (see
[`aratest replay`](cli.md#aratest-replay)).

### Replay identity

A record names each relation by kind, version, and source digest. Before
anything runs, replay checks every check of the record:

| Check | If it fails |
|---|---|
| the kind routes to a supplied relation | incompatible: `missing_kind` or `pending_kind` |
| the relation's version equals the recorded version | incompatible: `version_mismatch` |
| the relation's case schema equals the recorded one | incompatible: `schema_mismatch` |
| the saved binding, declared domain, and cases validate through the relation's models and save back to identical data | incompatible: `schema_mismatch` |
| the relation's source digest equals the recorded one | `RelationDriftWarning`; the check still runs |

Replay is all or nothing: if any check is incompatible, it raises
`ReplayCompatibilityError` listing all of them, and nothing runs.

The **version** is the compatibility contract. The **source digest** is a
drift alarm: a SHA-256 over the source of the module that defines the
relation and every module it statically imports inside the same top-level
package, including the package `__init__.py` files that run on import.
Module names and source bytes determine it; installation paths, timestamps,
and the Python version do not count, so a record survives a reinstall, and an
installed wheel gives the same digest as its source tree. Dependencies
outside that package (for a third-party relation, `aratest` itself) and
dynamic imports are not covered, so the digest is not proof that the same
code runs, and it is not a security signature. A changed digest under the
same version means the relation's code changed without a version bump:
compare the recomputed and recorded results before you trust either.

!!! note "Artifact revision"
    The saved binding records the artifact revision at bind time, but replay
    never opens the artifact, so it does not compare revisions. To find out
    whether a record still describes the current ARA, compare
    `record.checks[i].inputs.binding.revision` with
    `AraArtifact.load(path).revision`.

## Where next

- [Getting started](getting-started.md) runs this flow on an ARA from the
  command line.
- [Experiments](guide/experiments.md) covers experiment reports and agents.
- [Extending aratest](extending.md) shows how to write a relation, artifact,
  family, or agent.
