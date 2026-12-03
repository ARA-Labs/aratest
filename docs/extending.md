# Extending aratest

You can add relations, experiment families, experiment agents, and CLI
commands to `aratest` from your own Python distribution. `aratest` finds them
through four entry-point groups:

| Group | Entry name | Target | Used by |
|---|---|---|---|
| `aratest.relations` | the relation kind | a relation instance | [`RelationRegistry.default()`](reference/claims.md), so `bind`, `replay`, `aratest test`, `aratest replay`, `aratest catalog`, `aratest validate` |
| `aratest.families` | the family ID | an `ExperimentFamily` | [`FamilyRegistry.default()`](reference/experiments.md), `aratest validate`, `aratest continuous` |
| `aratest.agents` | the agent name | an `AgentFactory` callable | [`AgentRegistry.default()`](reference/experiments.md), `aratest continuous --agent NAME` |
| `aratest.commands` | the command name | a `typer.Typer` app | the `aratest` CLI ([plugin commands](cli.md#plugin-commands)) |

Installed means available: once your distribution is installed beside
`aratest`, every user in that environment sees its entries, with no
configuration step.

The [`dissclaimer`](dissclaimer/index.md) plugin that ships with `aratest` is
built this way: it registers the `openhands` agent under `aratest.agents` and
the `aratest continuous` command under `aratest.commands`, and no `aratest`
code imports it. Its source in `plugins/dissclaimer` is a complete, working
plugin to read beside this page.

This page builds one small extension, `aratest-example`, step by step:

- a relation `at_least`, "every run reaches a minimum score"
  (`src/aratest_example/at_least.py`);
- a family `score_seeds`, "run the training once per seed", and an agent
  `local-seeds` that runs those seeds in-process
  (`src/aratest_example/score_agent.py`);
- a command `aratest example` (`src/aratest_example/cli.py`);
- tests in `tests/`, outside `src/`.

[Concepts](concepts.md) explains the model (claims, relations, bindings,
cases, records) that the snippets use.

## Write a relation

A relation is the code that decides one kind of claim. It has:

- `kind`, its registry key and entry-point name;
- `version`, its replay contract;
- `domain_model`, a Pydantic model of the declaration's operands (the keys a
  `spec.yaml` property sets beside `kind`);
- `case_model`, a Pydantic model of one case;
- `bind(claim_id, domain, artifact)`, which copies what the relation needs
  from the artifact into a [`Binding`](reference/claims.md);
- `observe(binding, case)`, which reads one case;
- `fold(domain, observations)`, which decides from all observations;
- `refine(domain, decided)`, which may label the decision.

Write the relation in monoid form when you can. Inherit
`MonoidalRelation[D, C, S]` from `aratest.claims`, let `observe` return a
one-case state of type `S`, and define `empty`, `combine` and `decide` as a
commutative monoid. The class then inherits `fold` (built with
`monoidal_fold`) and a `refine` that returns `None`. In this form the decision
does not depend on case order or on how cases were split into batches,
[`check_relation_laws`](#check-the-monoid-laws) can search for law
violations, and `Accumulator` can check batches that arrive one at a time.

A relation that is not a monoid can inherit `Relation[D, C, O]` and define
its own `fold`. Any object that has all the members above also works without
inheriting anything.

`src/aratest_example/at_least.py`:

```python
"""`at_least`: every observed score reaches the declared minimum."""

from typing import ClassVar, Final

from pydantic import BaseModel

from aratest import Artifact, Case, Holds, Inconclusive, SchemaRef, Violated
from aratest.claims import Binding, Decided, MonoidalRelation, Witness


class Score(BaseModel, frozen=True, extra="forbid"):
    """One measured score: the case model."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="example.score", version="1")

    metric: str
    value: float


class AtLeastDomain(BaseModel, frozen=True, extra="forbid"):
    """The declaration's operands."""

    metric: str
    minimum: float


class AtLeastState(BaseModel, frozen=True):
    """How many scores were read, and the failing ones, sorted by case ID."""

    count: int = 0
    failures: tuple[tuple[str, float], ...] = ()


class AtLeast(MonoidalRelation[AtLeastDomain, Score, AtLeastState]):
    kind: ClassVar[str] = "at_least"
    version: ClassVar[str] = "1"
    domain_model: type[AtLeastDomain] = AtLeastDomain
    case_model: type[Score] = Score

    def bind(
        self, claim_id: str, domain: AtLeastDomain, art: Artifact
    ) -> Binding[AtLeastDomain, Score]:
        # Nothing to read from the artifact: the domain is the whole claim.
        return Binding[AtLeastDomain, Score](
            claim_id=claim_id, revision=art.revision, domain=domain
        )

    def observe(self, binding: Binding[AtLeastDomain, Score], case: Case[Score]) -> AtLeastState:
        score = case.value
        if score.value >= binding.domain.minimum:
            return AtLeastState(count=1)
        return AtLeastState(count=1, failures=((case.case_id, score.value),))

    def empty(self, domain: AtLeastDomain) -> AtLeastState:
        return AtLeastState()

    def combine(self, left: AtLeastState, right: AtLeastState) -> AtLeastState:
        return AtLeastState(
            count=left.count + right.count,
            failures=tuple(sorted(left.failures + right.failures)),
        )

    def decide(self, domain: AtLeastDomain, state: AtLeastState) -> Decided:
        if state.count == 0:
            return Decided(outcome=Inconclusive(), basis="no_scores")
        if not state.failures:
            return Decided(outcome=Holds(), basis="all_reach_minimum")
        witnesses = tuple(
            Witness(case_id=case_id, detail=f"{value} < {domain.minimum}")
            for case_id, value in state.failures
        )
        return Decided(outcome=Violated(witnesses=witnesses), basis="below_minimum")


AT_LEAST: Final[AtLeast] = AtLeast()
```

### Rules a relation follows

`bind` and `check` enforce most of these and raise `RelationContractError`
when a relation breaks them.

- **The case model names its schema.** It declares
  `case_schema: ClassVar[SchemaRef]`. The schema ID and version are what saved
  batches, records and experiment reports carry. Change the version when the
  case model changes incompatibly.
- **`version` is the replay contract.** Bump it whenever the same inputs could
  decide differently. Replay refuses a record made at another version (see
  [replay identity](concepts.md#replay-identity)).
- **The instance holds no configuration.** Every input belongs in the domain,
  the binding, or the cases, so `version` and the source digest keep
  describing what the relation does.
- **`bind` returns a plain `Binding`** for the requested claim, at the
  artifact's `revision`, with the validated domain. Copy into it every claim
  statement, condition, measurement or count that `observe` and `fold` read:
  checking and replay never reopen the artifact. When the artifact lacks
  something the relation needs, raise `MissingEvidence` from
  `aratest.claims`; `bind` turns it into a `NoVerdict` with reason
  `missing_evidence`.
- **Everything is pure.** `observe`, `fold`, `empty`, `combine` and `decide`
  never mutate their arguments, and states compare by value in a canonical
  form. Here the failures are sorted; without the sort, `combine(a, b)` and
  `combine(b, a)` differ and the commutativity law fails.
- **A fold decides `Holds`, `Violated` or `Inconclusive`.** A `Violated`
  outcome names at least one witness, and every witness is a case of the
  batch. A relation never returns `NoVerdict`: only the framework withholds a
  verdict, for example when coverage is incomplete.
- **The relation lives in an importable module**, not in a script you run
  directly. `bind` records a digest of the relation's source, and a class
  defined in `__main__` has none:

  ```text
  RelationDigestError: cannot digest the source of module '__main__': a relation
  defined in __main__ has no importable source; define it in a module
  ```

### Use the relation from code

Before the package is installed, pass the relation to the registry in code
with `RelationRegistry.default().with_(...)`. The module only has to be
importable:

```python
from aratest import (
    CaseBatch,
    Declaration,
    InMemoryArtifact,
    RelationRegistry,
    Violated,
    bind,
    check,
    replay,
)

from aratest_example.at_least import AT_LEAST, Score

artifact = InMemoryArtifact.of_claims({"C01": "Every run reaches an accuracy of at least 0.8."})
relations = RelationRegistry.default().with_(AT_LEAST)
declaration = Declaration(
    claim_id="C01", kind="at_least", domain={"metric": "accuracy", "minimum": 0.8}
)
claim = bind(declaration, artifact, case_model=Score, relations=relations)

scores = [0.91, 0.84, 0.78]
batch = CaseBatch.of(
    Score,
    {f"seed-{seed}": Score(metric="accuracy", value=value) for seed, value in enumerate(scores)},
)
result = check(claim, batch)
assert isinstance(result.outcome, Violated)
print(result.outcome.witnesses)

report = replay(result.record, relations=relations)
assert not report.mismatched
print(result.record.checks[0].inputs.relation)
```

```text
(Witness(case_id='seed-2', detail='0.78 < 0.8'),)
kind='at_least' version='1' source_digest='95ed953e244eabf3e4bf05f276bb236ddf4e1b5279a4485e9346505520447a07'
```

`case_model=Score` types the claim as `BoundClaim[Score]`, so mypy checks
the case type of every batch you pass to `check`. The record carries the
relation's kind, version and source digest.

### Check the monoid laws

`check_relation_laws` uses Hypothesis to generate batches of cases, splits
them into partitions, and checks left and right identity, associativity,
commutativity, and that `fold` agrees with the monoid. Give it the relation,
a strategy of case values, and a binding:

```python
from hypothesis import strategies as st

from aratest.claims import Binding, check_relation_laws

from aratest_example.at_least import AT_LEAST, AtLeastDomain, Score

SCORES = st.builds(Score, metric=st.just("accuracy"), value=st.floats(0, 1))
DOMAIN = AtLeastDomain(metric="accuracy", minimum=0.8)


def test_at_least_satisfies_the_monoid_laws() -> None:
    binding = Binding[AtLeastDomain, Score](claim_id="C01", revision="test", domain=DOMAIN)
    check_relation_laws(AT_LEAST, SCORES, binding=binding)
```

Call it from a plain test, never from inside a `@given` test: Hypothesis
rejects nested `@given`. When it finds a counterexample it raises
`RelationLawError`, whose `law` attribute names the failing law. Dropping the
`sorted` from `combine` above gives:

```text
at_least: commutativity fails: combine(a, b) is AtLeastState(count=2, failures=(('0#0', 0.0), ('0#1', 0.0))),
but combine(b, a) is AtLeastState(count=2, failures=(('0#1', 0.0), ('0#0', 0.0)))
(a observes ['0#0'], b observes ['0#1'], c observes [])
```

To test what the relation decides, draw whole batches with
`aratest.generators.case_batches` and state the property you expect:

```python
from hypothesis import given

from aratest import CaseBatch, Declaration, Holds, InMemoryArtifact, RelationRegistry, bind, check
from aratest.generators import case_batches


@given(case_batches(SCORES, case_model=Score, min_size=1))
def test_holds_exactly_when_every_score_reaches_the_minimum(batch: CaseBatch[Score]) -> None:
    artifact = InMemoryArtifact.of_claims({"C01": "Every run reaches 0.8."})
    declaration = Declaration(claim_id="C01", kind="at_least", domain=DOMAIN.model_dump())
    claim = bind(declaration, artifact, case_model=Score, relations=RelationRegistry.default())
    result = check(claim, batch)
    every = all(case.value.value >= DOMAIN.minimum for case in batch.cases)
    assert isinstance(result.outcome, Holds) == every
```

This test uses `RelationRegistry.default()`, so it runs against the installed
entry point (see [test against the installed wheel](#test-against-the-installed-wheel)).

### Relations that read reported numbers

`at_least` takes its cases from an experiment, so `aratest test` can check it
only on an experiment report (`--results`). A relation whose cases come from
the numbers an ARA already reports implements `ReportedRelation` from
`aratest.claims`: a relation plus `resolve(domain, measurements)`, which
returns the resolved `cases`, the `expected` size of the declared population,
and a `problems` entry (anything with a `detail` string) for each operand it
could not resolve. The domain must hold the full name of every metric `resolve`
reads, because `aratest test` uses those names to find the properties that an
[invalid evidence entry](cli.md#invalid-declarations-and-evidence-entries) can
affect. `is_reported_relation` recognizes one, and
`ReportedEvidence` from `aratest.generators` turns its resolution into a case
batch whose coverage names every problem. The catalog relations such as
`consistency` and `numeric_constraint` are reported relations; see
[relations](guide/relations.md).

## Write an artifact

`bind` reads an artifact through the [`Artifact`](reference/claims.md)
protocol: a `revision` string, which the binding records, and
`claim(claim_id)`, which returns the claim's `claim_id`, `statement` and
`conditions`, or raises `UnknownClaim`. Two extensions add capabilities:

| Protocol | Adds | Needed by |
|---|---|---|
| `Artifact` | `revision`, `claim(claim_id)` | `bind` |
| `MeasuredArtifact` | `measurements()`, a `MeasurementSet` | reported relations, `ReportedEvidence` |
| `DeclaringArtifact` | `declarations()`, a tuple of `Declaration` | `aratest.ara.check_spec` |

These are structural protocols: any class with these members works, and
nothing needs to inherit them. `AraArtifact` (from `aratest.ara`) reads an
ARA directory and is all three. `InMemoryArtifact` holds claims, a
`MeasurementSet` and declarations given in code, and is also all three.

This artifact reads claims and their properties from a lab notebook's JSON
export:

```python
import hashlib
import json
from dataclasses import dataclass

from aratest import Declaration
from aratest.claims import UnknownClaim


@dataclass(frozen=True)
class NotebookClaim:
    claim_id: str
    statement: str
    conditions: str | None = None


class NotebookArtifact:
    """Claims and their declarations kept in a lab notebook's JSON export."""

    def __init__(self, document: str) -> None:
        data = json.loads(document)
        self._revision = "notebook:" + hashlib.sha256(document.encode()).hexdigest()
        self._claims = {c["id"]: NotebookClaim(c["id"], c["statement"]) for c in data["claims"]}
        self._declared = tuple(
            Declaration(claim_id=c["id"], kind=p["kind"], domain=p["domain"])
            for c in data["claims"]
            for p in c["properties"]
        )

    @property
    def revision(self) -> str:
        return self._revision

    def claim(self, claim_id: str) -> NotebookClaim:
        try:
            return self._claims[claim_id]
        except KeyError:
            raise UnknownClaim(claim_id) from None

    def declarations(self) -> tuple[Declaration, ...]:
        return self._declared
```

Make `revision` change whenever the content changes, as the content hash does
here: records name the revision a claim was bound at. With two claims, one of
them declared with a kind nothing implements:

```python
from aratest import RelationRegistry, bind
from aratest.ara import check_spec

from aratest_example.at_least import AT_LEAST, Score

notebook = NotebookArtifact(
    json.dumps(
        {
            "claims": [
                {
                    "id": "C01",
                    "statement": "Every run reaches an accuracy of at least 0.8.",
                    "properties": [
                        {"kind": "at_least", "domain": {"metric": "accuracy", "minimum": 0.8}}
                    ],
                },
                {
                    "id": "C02",
                    "statement": "Training converges.",
                    "properties": [{"kind": "convergence", "domain": {}}],
                },
            ]
        }
    )
)
relations = RelationRegistry.default().with_(AT_LEAST)
claim = bind(notebook.declarations()[0], notebook, case_model=Score, relations=relations)
print(claim.inputs.binding.revision[:20])
for problem in check_spec(notebook, relations=relations):
    print(problem.claim_id, problem.reason, problem.detail)
```

```text
notebook:5ec5addf8ae
C02 unclassified no relation is registered for kind 'convergence'
```

## Define an experiment family

An experiment family tells an agent which experiment to run: an instruction,
a parameters model (what a claim's `spec.yaml` entry may set), and the case
model the report must hold. `ExperimentFamily.define` derives the JSON
schemas of both models. In `src/aratest_example/score_agent.py`:

```python
from typing import Final

from pydantic import BaseModel, Field

from aratest.experiments import ExperimentFamily

from aratest_example.at_least import Score


class ScoreSeedsParams(BaseModel, frozen=True, extra="forbid"):
    metric: str
    n_seeds: int = Field(ge=1)


SCORE_SEEDS: Final[ExperimentFamily] = ExperimentFamily.define(
    family_id="score_seeds",
    version="1",
    instruction="Train once per seed, 0 to n_seeds - 1, and report each run's metric.",
    params_model=ScoreSeedsParams,
    case_model=Score,
)
```

A claim selects a family with a `families` entry beside its properties in
`aratest/spec.yaml` (see [the spec file](guide/spec-file.md)):

```yaml
format_version: 7
evidence: {}
claims:
  - claim_id: C01
    properties:
      - {kind: at_least, metric: accuracy, minimum: 0.8}
    families:
      - family_id: score_seeds
        version: "1"
        params: {metric: accuracy, n_seeds: 3}
```

`aratest validate` resolves the family and reports which properties of the
claim accept its case model (`"compatible_properties": [0]` here).
`aratest test` does not run experiments; it ignores `families`.

`experiment_request(family, binding, ara_path=..., output_path=...)`
validates the binding's parameters against the family and builds the
[`ExperimentRequest`](reference/experiments.md) an agent receives: the task
text, the ARA path, the report's JSON schema, and the output path. It raises
`FamilyBindingMismatch` for a binding of another family or version, and
`FamilyParamsInvalid` for parameters the model rejects (`n_seeds: 0` here).

## Write an agent

An agent implements `ExperimentAgent`, and what you register under
`aratest.agents` is an `AgentFactory` that validates a configuration mapping
and returns a configured agent. [Agents](guide/experiments.md#agents) gives
the rules an agent and its factory follow. This agent, in the rest of
`score_agent.py`, runs the project's training function in-process, once per
seed, and publishes its report with `write_report_atomically`:

```python
from collections.abc import Callable, Mapping
from pathlib import Path

from aratest import CaseBatch
from aratest.experiments import ExperimentReport, ExperimentRequest, write_report_atomically


def train(seed: int) -> float:
    """Stands in for the project's own training entry point."""

    return 0.9 - 0.06 * seed


class LocalSeedAgent:
    """Runs `train` in this process, once per seed, and publishes the report."""

    def __init__(self, train: Callable[[int], float], *, metric: str, n_seeds: int) -> None:
        self._train = train
        self._metric = metric
        self._n_seeds = n_seeds

    def run(self, request: ExperimentRequest) -> Path:
        batch = CaseBatch.of(
            Score,
            {
                f"seed-{seed}": Score(metric=self._metric, value=self._train(seed))
                for seed in range(self._n_seeds)
            },
        )
        report = ExperimentReport(format_version="1", status="complete", batch=batch.saved())
        return write_report_atomically(report, request.output_path)


def create_agent(config: Mapping[str, object], /) -> LocalSeedAgent:
    """The `AgentFactory` registered under `aratest.agents`."""

    params = ScoreSeedsParams.model_validate(config)
    return LocalSeedAgent(train, metric=params.metric, n_seeds=params.n_seeds)
```

The next section runs it through `AgentGenerator`, described under
[Agents](guide/experiments.md#agents). For an agent that runs model-written
code in a sandbox, see the `openhands` agent of
[the dissclaimer plugin](dissclaimer/index.md).

## Add a command

A command is a `typer.Typer` app registered under `aratest.commands`; the
entry name becomes the command name. `aratest` imports your module only when
the command runs, but then its top level runs, so keep heavy imports inside
the command functions. Pass `add_completion=False`, or the sub-command shows
Typer's `--install-completion` options.

This command runs every family a claim selects with the `local-seeds` agent,
finding the family and the agent through the installed registries.
`src/aratest_example/cli.py`:

```python
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(help="Run the example experiments.", no_args_is_help=True, add_completion=False)


@app.command()
def kinds() -> None:
    """List the installed relation kinds."""

    from aratest import RelationRegistry

    for kind in RelationRegistry.default().names():
        typer.echo(kind)


@app.command()
def run(
    ara_dir: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    claim: Annotated[str, typer.Option("--claim", help="The claim whose families to run.")],
    out: Annotated[Path, typer.Option("--out", help="A new directory for the reports.")],
) -> None:
    """Run each experiment family the claim selects with the local-seeds agent."""

    from aratest.ara import AraArtifact
    from aratest.experiments import (
        AgentGenerator,
        AgentRegistry,
        FamilyRegistry,
        experiment_request,
    )

    if out.exists():
        raise typer.BadParameter(f"{out} already exists; reports go into a new directory")
    out.mkdir(mode=0o700)  # owned by you, writable by no one else
    ara = ara_dir.resolve()
    artifact = AraArtifact.load(ara)
    families = FamilyRegistry.default()
    create_agent = AgentRegistry.default().factory("local-seeds")
    for binding in artifact.family_bindings(claim):
        family = families.get(binding.family_id, binding.version)
        request = experiment_request(
            family, binding, ara_path=ara, output_path=out.resolve() / f"{binding.family_id}.json"
        )
        generator = AgentGenerator(
            create_agent(binding.params), request, case_model=family.case_model
        )
        batch = generator.generate()
        typer.echo(f"{out / request.output_path.name}: {len(batch.cases)} cases")
```

With the package installed, an ARA whose `logic/claims.md` has claim `C01`
and whose `aratest/spec.yaml` is the one [above](#define-an-experiment-family):

```console
$ aratest example run ara --claim C01 --out runs
runs/score_seeds.json: 3 cases
$ aratest test ara --claim C01 --results runs/score_seeds.json
ARA: ara
results: runs/score_seeds.json

C01: violated
  at_least@1: violated (witnesses: seed-2)
  record: .aratest/records/c86915eb59087b0538c7339969241cec3a90edadf430d8c8cf531f1d748a6e04.json

0 hold, 1 violated, 0 undecided; exit code 1
$ aratest replay .aratest/records
.aratest/records/c86915eb59087b0538c7339969241cec3a90edadf430d8c8cf531f1d748a6e04.json:
  C01 at_least@1: matches
    recorded:   violated (witnesses: seed-2)
    recomputed: violated (witnesses: seed-2)
exit code 1
```

Without `--results`, `aratest test` leaves the claim undecided, because
`at_least` needs cases from an experiment:

```console
$ aratest test ara
ARA: ara

C01: undecided
  at_least@1: no verdict (missing_evidence): not checked on reported evidence: kind 'at_least' needs example.score@1 cases from an experiment

0 hold, 0 violated, 1 undecided; exit code 4
```

[Check an experiment report](cli.md#check-an-experiment-report) describes
`--results` in full.

## Package the extension

### Entry points

One distribution can register entries in all four groups. Pin `aratest`
exactly: the members your relation inherits from `aratest.claims` (here
`fold` and `refine`) are outside its source digest, so a different `aratest`
release could change behaviour without any change you can see in a record.

```toml
[project]
name = "aratest-example"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["aratest==0.1.0"]

[project.entry-points."aratest.relations"]
at_least = "aratest_example.at_least:AT_LEAST"

[project.entry-points."aratest.families"]
score_seeds = "aratest_example.score_agent:SCORE_SEEDS"

[project.entry-points."aratest.agents"]
local-seeds = "aratest_example.score_agent:create_agent"

[project.entry-points."aratest.commands"]
example = "aratest_example.cli:app"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

Each target must match its group, or loading it fails with
`EntryPointTargetError`:

- a relation entry names an instance (not the class) whose `kind` equals the
  entry name;
- a family entry names an `ExperimentFamily` whose `family_id` equals the
  entry name;
- an agent entry names a callable;
- a command entry names a `typer.Typer` app.

A command whose import fails or whose target is not a `typer.Typer` app
exits 3 with one line on stderr naming the command, its distributions and the
kind of failure, never the exception text.

After installing, `aratest --help` lists the command as
`example   Provided by aratest-example.` without importing it, and the
relation is routed like a built-in one:

```console
$ aratest example kinds
at_least
best_baseline_consistency
...
threshold
$ aratest catalog --kind at_least
{
  "relations": [
    {
      "kind": "at_least",
      "version": "1",
      ...
      "reported_evidence": false
    }
  ],
  ...
```

`FamilyRegistry.default().names()` now includes `score_seeds`, and
`AgentRegistry.default().names()` is `('local-seeds',)`. `aratest catalog`
lists installed relations, but its `families` list holds only the built-in
families.

### Discovery, precedence, and collisions

- **Discovery reads metadata only.** The registries and `aratest --help` list
  names from installed metadata without importing anything. A relation,
  family or agent module is imported when its name is first used, and a
  command module when the command runs.
- **In-code entries never shadow installed ones.**
  `RelationRegistry.with_(...)` and `FamilyRegistry.with_(...)` refuse a kind
  or family ID that is already installed, so code cannot silently change what
  an installed kind means. Once your package is installed, use the default
  registries:

  ```text
  DuplicateRelationKind: kind 'at_least' is installed by aratest-example
  (aratest_example.at_least:AT_LEAST) and cannot be registered again by AtLeast
  DuplicateFamily: family 'score_seeds' is installed and cannot be given again in code
  ```

- **Two installed rows for one name are a collision, not a choice.** No
  distribution wins. The error is raised when the name is used, and only then:
  other kinds and commands keep working. With a second distribution that also
  registers `at_least` and `example`:

  ```console
  $ aratest test ara --claim C01 --results runs/score_seeds.json
  error: a relation cannot be loaded: 'aratest.relations' entry point 'at_least' is declared 2 times, by aratest-clash (aratest_example.at_least:AT_LEAST), aratest-example (aratest_example.at_least:AT_LEAST); exactly one row may declare it
  $ aratest example kinds
  error: plugin command 'example' from aratest-clash, aratest-example could not be loaded: it is registered 2 times
  ```

  Both exit with code 3.
- **Built-in command names are reserved.** A plugin command named `test`,
  `replay`, `catalog`, `evidence` or `validate`, or with a name that is not
  ASCII letters, digits, `-` and `_` starting with a letter or digit, is
  ignored with a warning on stderr, such as
  `warning: ignored plugin command 'test' from aratest-clash: reserved for a built-in command`.
- **A pending kind becomes available when installed.** A kind that `aratest`
  names but does not implement yet (`generalization`, `round_trip`,
  `closure`, `algebraic`, `occurrence`, `ordering`) routes to your relation
  once you register one under that kind.

### Replay identity

Every record names the relation that decided it by kind, version, and source
digest; [replay identity](concepts.md#replay-identity) gives the checks replay
makes and what the digest covers. In `aratest-example`, editing `at_least.py`
or `aratest_example/__init__.py` changes the digest of `at_least`; editing
`score_agent.py` or `cli.py` does not, since `at_least.py` does not import
them.

Changing a comment in `at_least.py` and reinstalling gives:

```console
$ aratest replay .aratest/records
warning: .aratest/records/c869...e04.json: relation 'at_least' version '1' changed source: recorded digest 95ed953e244e..., installed digest 28638b8da891...
.aratest/records/c869...e04.json:
  C01 at_least@1: matches, source digest drift
    recorded:   violated (witnesses: seed-2)
    recomputed: violated (witnesses: seed-2)
exit code 1
```

Bumping `version` to `"2"` gives:

```console
$ aratest replay .aratest/records
error: .aratest/records/c869...e04.json: the record cannot be replayed: check 0 (C01, at_least): version_mismatch
...
exit code 3
```

The digest is a drift alarm, not a signature: `version` is the contract.
Bump it whenever a change could alter a decision, and leave it alone for
changes that cannot (a comment, a rename, a refactor).

### Test against the installed wheel

Run your tests against the installed distribution, not only the source tree,
so the entry points are exercised too. From the `aratest-example` directory,
build a wheel and install it into a fresh environment, which pulls in the
pinned `aratest`:

```console
$ uv build --wheel -o wheels .
$ uv venv -p 3.12 venv
$ VIRTUAL_ENV=venv uv pip install wheels/aratest_example-0.1.0-py3-none-any.whl pytest
$ venv/bin/python -m pytest -q tests
..                                                                       [100%]
2 passed in 3.33s
```

Keep the tests outside `src/` so they import the installed package. The two
tests from [check the monoid laws](#check-the-monoid-laws) pass, and the
second one routes `at_least` through `RelationRegistry.default()`, the
installed entry point. Then run the installed `aratest` command once by hand
(`aratest --help`, `aratest catalog --kind at_least`, your own command) to
check the CLI side.
