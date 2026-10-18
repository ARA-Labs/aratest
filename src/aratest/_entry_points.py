"""Metadata-only discovery and single-target loading of installed entry points.

`discover(group)` reads the installed distributions' entry-point metadata for
one group and imports nothing. `load(refs)` imports the one target a name
selects, and refuses to choose when several rows share that name. Consumers
validate the loaded object themselves: the relation registry checks the
`Relation` contract and that the target's `kind` equals the entry name.

An `EntryPointRef` is metadata read from trusted installed distributions. It
is not serialized authority: nothing here reads a ref back from a record and
imports it.

This module imports nothing from `aratest`, so every `aratest` layer can use
it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib import metadata
from types import MappingProxyType
from typing import Final

from packaging.utils import canonicalize_name

UNKNOWN_DISTRIBUTION: Final[str] = "<unknown distribution>"
"""The distribution name recorded for an entry point whose distribution has no name."""


@dataclass(frozen=True, slots=True)
class EntryPointRef:
    """One installed entry-point row: its group, name, target, and distribution.

    `value` is the `module:attribute` target. `distribution` is the
    distribution's `Name` metadata, or `UNKNOWN_DISTRIBUTION`.
    """

    group: str
    name: str
    value: str
    distribution: str


def _sort_key(ref: EntryPointRef) -> tuple[str, str, str]:
    return (canonicalize_name(ref.distribution), ref.distribution, ref.value)


def _describe(ref: EntryPointRef) -> str:
    return f"{ref.distribution} ({ref.value})"


class EntryPointError(Exception):
    """An installed entry point cannot be discovered, selected, or loaded."""


class EntryPointMetadataError(EntryPointError):
    """An installed distribution declares a malformed row in an entry-point group.

    Raised at discovery, before any target is imported.
    """

    def __init__(self, group: str, distribution: str, detail: str) -> None:
        super().__init__(
            f"distribution {distribution} declares a malformed {group!r} entry point: {detail}"
        )
        self.group = group
        self.distribution = distribution
        self.detail = detail


class DuplicateEntryPointError(EntryPointError):
    """Several installed rows declare one name in one group.

    `distributions` is sorted and names the distribution of every row, so a
    distribution that declares the name twice appears twice. The message
    names every row's distribution and target.
    """

    def __init__(self, refs: Iterable[EntryPointRef]) -> None:
        ordered = tuple(sorted(refs, key=_sort_key))
        first = ordered[0]
        rows = ", ".join(_describe(ref) for ref in ordered)
        super().__init__(
            f"{first.group!r} entry point {first.name!r} is declared {len(ordered)} times, "
            f"by {rows}; exactly one row may declare it"
        )
        self.group = first.group
        self.name = first.name
        self.distributions = tuple(ref.distribution for ref in ordered)


class EntryPointLoadError(EntryPointError):
    """Importing an entry point's target raised; the original exception is the cause."""

    def __init__(self, ref: EntryPointRef) -> None:
        super().__init__(
            f"{ref.group!r} entry point {ref.name!r} from {_describe(ref)} failed to load"
        )
        self.group = ref.group
        self.name = ref.name
        self.distribution = ref.distribution


class EntryPointTargetError(EntryPointError):
    """An entry point loaded, but its target is not what its group requires."""

    def __init__(self, ref: EntryPointRef, detail: str) -> None:
        super().__init__(
            f"{ref.group!r} entry point {ref.name!r} from {_describe(ref)} "
            f"has an invalid target: {detail}"
        )
        self.group = ref.group
        self.name = ref.name
        self.distribution = ref.distribution
        self.detail = detail


def _distribution_name(entry_point: metadata.EntryPoint) -> str:
    distribution = entry_point.dist
    if distribution is None:
        return UNKNOWN_DISTRIBUTION
    name: object = distribution.name
    if not isinstance(name, str) or name.strip() == "":
        return UNKNOWN_DISTRIBUTION
    return name


def discover(group: str) -> Mapping[str, tuple[EntryPointRef, ...]]:
    """Every installed row of `group`, keyed by entry name, without importing a target.

    Names are sorted, and each name's rows are sorted by normalized
    distribution name and then target, so the result does not depend on the
    order distributions appear on the path. A name with several rows keeps
    them all; `load` refuses to choose between them. A blank name raises
    `EntryPointMetadataError` naming its distribution.
    """

    rows: dict[str, list[EntryPointRef]] = {}
    for entry_point in metadata.entry_points(group=group):
        distribution = _distribution_name(entry_point)
        if entry_point.name.strip() == "":
            raise EntryPointMetadataError(
                group, distribution, f"blank entry name for target {entry_point.value!r}"
            )
        ref = EntryPointRef(
            group=group, name=entry_point.name, value=entry_point.value, distribution=distribution
        )
        rows.setdefault(ref.name, []).append(ref)
    return MappingProxyType(
        {name: tuple(sorted(rows[name], key=_sort_key)) for name in sorted(rows)}
    )


def load(refs: tuple[EntryPointRef, ...]) -> tuple[EntryPointRef, object]:
    """Import the single target `refs` declares and return it with its row.

    Several rows are a collision, even from one distribution or with equal
    targets: `DuplicateEntryPointError` is raised before anything is
    imported. An exception raised while importing is wrapped in
    `EntryPointLoadError`, chained to the original. An empty `refs` is a
    caller error and raises `ValueError`.
    """

    if not refs:
        raise ValueError("load needs the rows of one installed entry point; got none")
    if len(refs) > 1:
        raise DuplicateEntryPointError(refs)
    ref = refs[0]
    entry_point = metadata.EntryPoint(name=ref.name, value=ref.value, group=ref.group)
    try:
        target = entry_point.load()
    except Exception as error:
        raise EntryPointLoadError(ref) from error
    return ref, target
