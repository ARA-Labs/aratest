# AGENTS.md — Project Context for Coding Agents

## Repository scope

This repository ships two packages: `aratest` (`src/aratest`), the claim-testing library and CLI, and `dissclaimer` (`plugins/dissclaimer`), the `aratest` plugin with the experiment agents and continuous testing.

## Development

- Use `typer` for CLIs.
- Do not use regular expressions in project code, schemas, or tests. Prefer framework validation and explicit structured data; identifiers are nonempty opaque strings.
- Use f-strings for string interpolation.
- Fully and well type all functions with input/return type hints; type global constants.
  - Prefer `TypedDict`, `Literal`, `Protocol`, `TypeVar` from `typing` when appropriate.
  - Give `Literal` type aliases descriptive names; never touch `__args__` (use `typing.get_args()`).
  - Prefer `Protocol` over `abc`, design abstract like traits and type classes for composition. Limit the use of sub-type polymorphism.
- Check the library's built-in typing support before writing your own
  parser, validator, or `cast`. If the annotation carries the constraint
  (e.g. a `Literal` alias on a `typer.Option`), most modern libraries
  already enforce it and generate matching help/error output — a hand-rolled
  `_parse_x` + `cast` is dead code. Confirm with a 5-line REPL check
  against the pinned version; don't assume the feature is missing.
- Always use Pydantic (`BaseModel`) for data models — including on-disk records, config, and any structure that crosses a serialization boundary. Reserve `TypedDict` for internal-only shapes that never need runtime validation.
- `docs/` may refer only to code and to other `docs/` pages. Do not link to run logs or other run outputs: only `docs/` is published, so those references break or go stale.
- Use semantic commit messages for both commits and PR titles.
- Import other packages only through their public names. Ruff's `PLC2701` (`import-private-name`) enforces this in `plugins/dissclaimer/src`: its nested `ruff.toml` turns on preview mode with `explicit-preview-rules` and selects the rule, and ruff is pinned exactly in the `dev` group because preview rules can change between releases. The rule flags private module paths and underscore names in `from` imports and in `import aratest._x as y`, but not a plain `import aratest._x`; review catches that form. The test trees are not linted for it: each is the white-box suite of its own package and may import that package's private modules, but never another package's private names (checked in review).
- Core package tests use the actual production APIs and inline data. No mocks or monkeypatching, no pytest fixtures or shared fixture factories, no golden or stored input files, no test-only packages, relations, agents, or executors, and no trivial assertions on constants, defaults, wording, exports, or forwarding. A test that needs real files uses its own `tempfile.TemporaryDirectory()` context.

## Testing

- Test only the core logic of the framework, `aratest`. Do not write tests for experiment running or other scaffolding, such as the agent runtime and continuous service in `dissclaimer`; check those with real smoke runs.
- Test only behaviour a user of the package relies on. For `aratest` that means:
  - the outcomes and witnesses of `bind`, `check`, and `replay`;
  - relation verdicts and the monoid laws;
  - parsing of reported evidence and `spec.yaml`;
  - the status and coverage rules of experiment reports;
  - entry-point routing and the replay-identity rules;
  - CLI exit codes and the plugin-command rules.
- Do not test import boundaries, module layout, `__all__` sizes, byte-exact fixtures or rendered text, or test helpers, and do not re-check what mypy or ruff already enforce.
- Express architecture rules as lint configuration, not tests. For example, a nested `ruff.toml` can ban imports with `TID251` (`flake8-tidy-imports.banned-api`). A nested `banned-api` table replaces the root table instead of merging with it, so repeat the root bans there.
- Do not over-test: only the logic, do not assert file paths or fixtures.
- Abstract property that the functions must hold if possible, use `hypothesis` property-based testing.
- Parametrize the tests with `pytest` if possible
- Do not write tautological tests: asserting that a substring appears in a
  hardcoded string constant defined in the same repo only fires when someone
  intentionally rewrites the constant, so the test can't catch a bug — it just
  duplicates the constant. Test behavior (what the code does with the string),
  not the string's own contents.
- A check whose failure mode is silence is worse than no check, always make the tests clear and easily understood.

## Versioning

Follows [SemVer](https://semver.org/). Every package in this repository (`aratest` and `dissclaimer`) shares one version, read from the root `VERSION` file by `packaging/metadata_hook.py`. A package that depends on another workspace package pins it exactly (`aratest=={version}`), and so does the `aratest[dissclaimer]` extra (`dissclaimer=={version}`).

- Every feature PR bumps the patch version and adds a `CHANGELOG.md` entry under `## [Unreleased]`.
- Every changelog entry starts with the package it touches, for example `- **aratest:** ...`; an entry that touches several packages names them all (`- **aratest, dissclaimer:** ...`), and an entry about repository-wide tooling that belongs to no package (root lint configuration, root tests, `docs/`) uses `- **workspace:** ...`.
- No need to update version in `chore`, `docs`, and `tests` PRs.
- Follow [Keep a Changelog](https://keepachangelog.com/): `Added` / `Changed` / `Fixed` / `Removed`.
- To release, move the `## [Unreleased]` entries under a `## [<VERSION>]` heading, merge, and push the tag `v<VERSION>` on `main`. `.github/workflows/release.yml` checks that the tag names `VERSION`, builds both wheels, and creates the GitHub release with them from that changelog section. The packages are not on PyPI, so never document `pip install aratest` or `pip install dissclaimer`: anyone could register those names.

