"""The continuous testing service behind `aratest continuous`.

`cli.app` is registered under `aratest.commands` as `continuous`. The service
keeps an installed experiment agent producing case batches for an ARA's
family bindings, checks each batch with `aratest`'s `check`, saves every
violation as a `CheckRecord` that `aratest replay` reproduces without this
package, merges complete batches across runs with `Accumulator`, and resumes
from its journal after a crash. It never writes into the ARA.

Importing this package imports nothing; `aratest continuous --help` imports
only `cli` and what it needs, and no OpenHands module.
"""
