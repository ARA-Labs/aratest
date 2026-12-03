# aratest:  property-based testing for research claims

`aratest` checks the claims of an
[Agent-Native Research Artifact](https://github.com/ARA-Labs/Agent-Native-Research-Artifact)
(ARA) against the numbers the ARA reports and against fresh experiment results.
You declare, for each claim, the properties that must be true if the claim is,
and `aratest` decides each one: it holds, it is violated with a witness that
names the failing case, or it stays undecided. Every violation is saved as a
self-contained record that `aratest replay` can recheck later without the ARA.

## Install

Install from GitHub with [uv](https://docs.astral.sh/uv/):

```console
uv venv --python 3.12
source .venv/bin/activate
uv pip install "git+https://github.com/ARA-Labs/aratest.git@v0.1.3"
```

`aratest` needs at least Python 3.12.

## Quick example

Given an ARA whose `evidence/tables/accuracy.md` reports Ours at 95.1 and
Baseline at 95.9 on SVHN, this `aratest/spec.yaml` tests the claim
"Ours beats Baseline on every benchmark":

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

## Where the declarations come from

By design, the agent that does the research writes `aratest/spec.yaml` while it
works. The ARA
[`research-manager`](https://github.com/ARA-Labs/Agent-Native-Research-Artifact)
skill already records each claim with what would disprove it and the evidence
behind it. A declaration states the same information in a form that `aratest`
can check, so it needs no new experiment. After that, `aratest test my-ara` is
the whole check. It runs on a CPU and calls no model, and the same command
checks again after a result changes.

The released `research-manager` does not write declarations yet. We plan to add
this step to the skill. Until then, write `aratest/spec.yaml` yourself or ask an
agent to write it, and review that each declaration says what its claim says.
[The spec file](https://github.com/ARA-Labs/aratest/blob/main/docs/guide/spec-file.md)
describes the format.

## Packages

This repository ships two distributions that share one version:

- **`aratest`**: the library and the `aratest` command. It reads an ARA,
  checks declared properties with a catalog of relations, and saves and
  replays check records. It needs no model provider and no Docker.
- **`dissclaimer`**: an optional plugin with the `openhands` experiment agent,
  the `aratest continuous` command, and an agent skill. Install it with
  both packages from GitHub:

  ```console
  uv pip install \
    "git+https://github.com/ARA-Labs/aratest.git@v0.1.3" \
    "git+https://github.com/ARA-Labs/aratest.git@v0.1.3#subdirectory=plugins/dissclaimer"
  ```

## Documentation

- [Getting started](https://github.com/ARA-Labs/aratest/blob/main/docs/getting-started.md)
- [Concepts](https://github.com/ARA-Labs/aratest/blob/main/docs/concepts.md)
- [The spec file](https://github.com/ARA-Labs/aratest/blob/main/docs/guide/spec-file.md)
- [Relations and families](https://github.com/ARA-Labs/aratest/blob/main/docs/guide/relations.md)
- [Command line](https://github.com/ARA-Labs/aratest/blob/main/docs/cli.md)
- [Extending aratest](https://github.com/ARA-Labs/aratest/blob/main/docs/extending.md)
- [dissclaimer](https://github.com/ARA-Labs/aratest/blob/main/docs/dissclaimer/index.md)

## Development

The repository is a [uv](https://docs.astral.sh/uv/) workspace:

```console
uv sync --all-packages
uv run pytest
uv run ruff check .
uv run mypy src plugins/dissclaimer/src packaging
```

## License

MIT. See [LICENSE](https://github.com/ARA-Labs/aratest/blob/main/LICENSE).
