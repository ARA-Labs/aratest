# API reference

The reference is generated from the docstrings and type hints of the installed
packages.

Most programs need only the top-level [`aratest`](aratest.md) package: it
exports the three operations (`bind`, `check`, `replay`), the declaration and
artifact models, case batches, the relation registry, the outcomes, and the
check record. The subpackages hold the extension contracts, the errors, and the
built-in catalog:

| Module | Contents |
|---|---|
| [`aratest.claims`](claims.md) | The claim model: declarations, relations, cases, outcomes, bindings, and the evaluator |
| [`aratest.ara`](ara.md) | Reading an ARA directory: claims, `spec.yaml`, the evidence map, measurements |
| [`aratest.catalog`](catalog.md) | The built-in relations and experiment families |
| [`aratest.experiments`](experiments.md) | Experiment requests, reports, families, and the agent protocol |
| [`aratest.generators`](generators.md) | Case generators, their combinators, and reported evidence |
| [`aratest.records`](records.md) | Saving, loading, merging, and replaying check records |
| [Parsers](parsers.md) | `aratest.parser`, `aratest.schema`, and `aratest.evidence`: the claims-file and evidence-table parsers |
| [`dissclaimer`](dissclaimer.md) | The OpenHands experiment agent and continuous testing |
