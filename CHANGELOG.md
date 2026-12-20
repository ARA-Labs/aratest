# Changelog

All notable changes to `aratest` and `dissclaimer` are documented here. Both
packages share one version. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.4]

The packages are released on GitHub only. They are not on PyPI.

### Fixed

- **aratest:** `numeric_constraint` in `mode: rounded` now holds only when the
  value prints as `target` under every tie rule. A derived or reduced interval
  must lie in the open band `(target - quantum/2, target + quantum/2)`; the
  closed band let `mean(1.0, 1.2)` hold for `1.1` at quantum `0.1`, which
  round-half-to-even contradicts. One unreduced cell printed as `target` at
  precision `quantum` still holds by identity. `violated` still needs a
  disjoint interval. A `target` that is not a whole multiple of `quantum` now
  fails validation.

## [0.1.3]

The packages are released on GitHub only. They are not on PyPI.

### Changed

- **aratest, dissclaimer:** one invalid declaration no longer costs the other
  claims of an ARA their verdicts. `aratest test` leaves a claim with an invalid
  declaration undecided as a whole (`no verdict`, with the new reason
  `invalid_declaration`), and leaves the properties that may need an invalid
  evidence map entry undecided (`missing_evidence`). It checks everything else.
  The exit code is still 2, also when another claim is violated, and the
  problems are on stderr, in the text output, and in the new JSON fields
  `problems` (per claim) and `evidence_problems`. A run that exited 2 with an
  empty stdout can now print a result. Files that cannot be read at all still
  refuse everything, and `aratest validate` is unchanged.

### Added

- **aratest:** `AraArtifact.load(..., isolate_problems=True)`, with
  `claim_problems`, `evidence_problems`, `declared_claims`, and `for_property`,
  which gives a property only evidence that an invalid entry cannot change.

### Fixed

- **aratest:** `consistency`, `comparative`, `best_baseline_consistency`, and
  `compound_consistency` decide a comparison of printed numbers only if the
  answer holds for every pair of values that would print this way. Before, the
  rule used half the coarser printed unit, so it could decide 80 against 79.5,
  and it did not scale the rounding error of a ratio comparison. The ID check of
  `compound_consistency` ignored rounding and accepted equal prints as "not
  worse". These relations are now version 2, so `replay` refuses records that
  were saved with version 1; replay those with `aratest` 0.1.0.
- **aratest:** a number printed with a percent sign is never compared with one
  printed without it, so `93.2%` no longer counts as greater than `0.95`. A
  measurement records the sign in the new field `percent`. `numeric_constraint`
  applies the same rule to differences, distances, means, and comparisons of two
  terms, and to the two sides of a ratio.
- **aratest:** a remark such as `(approx.)` or `(estimated)` after a number marks
  it as approximate, and `0,123` is a label instead of the number 123.
- **aratest, dissclaimer:** the documentation and the hint of `aratest continuous`
  no longer tell users to install from PyPI, where the two names are not
  registered.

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

[Unreleased]: https://github.com/ARA-Labs/aratest/compare/v0.1.3...HEAD
[0.1.3]: https://github.com/ARA-Labs/aratest/compare/v0.1.0...v0.1.3
[0.1.0]: https://github.com/ARA-Labs/aratest/releases/tag/v0.1.0
