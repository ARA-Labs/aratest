# Changelog

All notable changes to `aratest` and `dissclaimer` are documented here. Both
packages share one version. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0]

First public release.

### Added

- **aratest:** the claim model and its three operations, `bind`, `check`, and
  `replay`, with check records that replay without the original ARA.
- **aratest:** the ARA reader for `logic/claims.md` and `aratest/spec.yaml`
  (format version 7), and the evidence-table parser.
- **aratest:** the relation catalog: `consistency`, `comparative`,
  `best_baseline_consistency`, `compound_consistency`, `numeric_constraint`,
  `reported_count`, `reference_agreement`, `differential`, `equivalence`,
  `invariant`, `monotonic`, and `threshold`, and the experiment families
  `config_substitution`, `null_calibration`, `order_permutation`, and
  `seed_resampling`.
- **aratest:** the `aratest` command: `test`, `replay`, `catalog`,
  `evidence`, and `validate`, with plugin commands from the
  `aratest.commands` entry-point group.
- **dissclaimer:** the `openhands` experiment agent and the
  `aratest continuous` command.

[Unreleased]: https://github.com/ARA-Labs/aratest/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/ARA-Labs/aratest/releases/tag/v0.1.0
