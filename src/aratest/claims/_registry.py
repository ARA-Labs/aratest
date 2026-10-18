"""The relation registry: route a declaration's kind to the relation that decides it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any, Final, Literal, cast, get_args

from pydantic import BaseModel

from aratest._entry_points import (
    EntryPointRef,
    EntryPointTargetError,
    discover,
    load,
)
from aratest.claims._relation import Relation
from aratest.claims._text import NonEmptyText

RELATION_ENTRY_POINT_GROUP: Final[str] = "aratest.relations"
"""The entry-point group installed relations register under.

The entry name is the relation's `kind`; the target is a relation instance.
"""


class RelationContractError(TypeError):
    """An object registered as a relation does not meet the `Relation` contract."""


class DuplicateRelationKind(ValueError):
    """Two relations claim the same kind in one registry."""


PendingKind = Literal[
    "generalization", "round_trip", "closure", "algebraic", "occurrence", "ordering"
]
"""Relation kinds the design names but no relation implements yet."""

PENDING_KINDS: Final[frozenset[str]] = frozenset(get_args(PendingKind))


class Pending(BaseModel, frozen=True, extra="forbid"):
    """A kind the design names but no registered relation implements yet.

    A routing outcome, not an error: binding turns it into a typed reason.
    """

    kind: NonEmptyText


class Unclassified(BaseModel, frozen=True, extra="forbid"):
    """A kind no registered relation and no pending entry names.

    A routing outcome, not an error: binding turns it into a typed reason.
    """

    kind: NonEmptyText


_METHODS: Final[tuple[str, ...]] = ("bind", "observe", "fold", "refine")


def _check_relation(relation: object) -> Relation[Any, Any, Any]:
    """Return `relation` when it meets the `Relation` contract; raise otherwise.

    The attributes are checked explicitly: a `runtime_checkable` Protocol would
    check only that the names exist.
    """

    name = type(relation).__qualname__
    kind = getattr(relation, "kind", None)
    if not isinstance(kind, str) or kind.strip() == "":
        raise RelationContractError(f"relation {name} has kind {kind!r}, not a nonblank string")
    version = getattr(relation, "version", None)
    if not isinstance(version, str) or version.strip() == "":
        raise RelationContractError(
            f"relation {name} (kind {kind!r}) has version {version!r}, not a nonblank string"
        )
    for attribute in ("domain_model", "case_model"):
        model = getattr(relation, attribute, None)
        if not (isinstance(model, type) and issubclass(model, BaseModel)):
            raise RelationContractError(
                f"relation {name} (kind {kind!r}) has {attribute} {model!r}, "
                "not a Pydantic model class"
            )
    for method in _METHODS:
        if not callable(getattr(relation, method, None)):
            raise RelationContractError(
                f"relation {name} (kind {kind!r}) has no callable {method!r}"
            )
    # A Protocol that is not runtime-checkable cannot narrow `object`; the
    # checks above are the narrowing.
    return cast(Relation[Any, Any, Any], relation)


def _check_target(kind: str, ref: EntryPointRef, target: object) -> Relation[Any, Any, Any]:
    """Return `target` when it is a relation instance whose kind is `kind`, its entry name."""

    if isinstance(target, type):
        raise EntryPointTargetError(
            ref, f"the target is the class {target.__qualname__}; register an instance of it"
        )
    try:
        relation = _check_relation(target)
    except RelationContractError as error:
        raise EntryPointTargetError(ref, str(error)) from error
    if relation.kind != kind:
        raise EntryPointTargetError(
            ref, f"the target has kind {relation.kind!r}, but its entry name is {kind!r}"
        )
    return relation


class RelationRegistry:
    """The relations available to `bind`, keyed by kind, fixed after construction.

    A registry holds two sources: relations given in code, and `installed`
    entry-point metadata, which `default()` reads from the
    `aratest.relations` group of the installed distributions. Installed
    targets are imported only when their kind is routed.

    `route(kind)` returns, in order: the relation given in code; the
    installed relation, loaded and validated; `Pending` for a kind the design
    names but nothing implements yet; or `Unclassified`. An installed or
    in-code relation therefore takes precedence over a pending entry: that is
    how a pending kind becomes available.

    A kind is never given twice: two in-code relations, or an in-code
    relation for an installed kind, raise `DuplicateRelationKind`. Two
    installed rows for one kind raise `DuplicateEntryPointError` when that
    kind is routed, and only then.

    Lookup returns `Relation[Any, Any, Any]`: the registry holds relations of
    different domain and case types. `bind` checks the case model.
    """

    __slots__ = ("_installed", "_relations")

    _relations: Mapping[str, Relation[Any, Any, Any]]
    _installed: Mapping[str, tuple[EntryPointRef, ...]]

    def __init__(
        self,
        relations: Iterable[Relation[Any, Any, Any]] = (),
        *,
        installed: Mapping[str, tuple[EntryPointRef, ...]] | None = None,
    ) -> None:
        """Register `relations` beside the `installed` entry-point rows, keyed by kind.

        `installed` is metadata from trusted installed distributions, as
        `default()` reads it; it is empty for a wholly explicit registry.
        """

        snapshot = MappingProxyType(dict(installed or {}))
        table: dict[str, Relation[Any, Any, Any]] = {}
        for candidate in relations:
            relation = _check_relation(candidate)
            kind = relation.kind
            if kind in table:
                raise DuplicateRelationKind(
                    f"kind {kind!r} is registered by {type(table[kind]).__qualname__} "
                    f"and again by {type(relation).__qualname__}"
                )
            rows = snapshot.get(kind, ())
            if rows:
                sources = ", ".join(sorted(f"{row.distribution} ({row.value})" for row in rows))
                raise DuplicateRelationKind(
                    f"kind {kind!r} is installed by {sources} "
                    f"and cannot be registered again by {type(relation).__qualname__}"
                )
            table[kind] = relation
        object.__setattr__(self, "_relations", MappingProxyType(table))
        object.__setattr__(self, "_installed", snapshot)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("a RelationRegistry cannot be changed; use with_(...)")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a RelationRegistry cannot be changed; use with_(...)")

    @classmethod
    def default(cls) -> RelationRegistry:
        """The relations installed under the `aratest.relations` entry-point group.

        Only metadata is read: no relation is imported until its kind is
        routed. Every pending kind no installed relation implements still
        routes to `Pending`.
        """

        return cls((), installed=discover(RELATION_ENTRY_POINT_GROUP))

    def with_(self, *relations: Relation[Any, Any, Any]) -> RelationRegistry:
        """A new registry holding this one's relations, its installed rows, and `relations`.

        Re-registering a kind, in code or over an installed kind, raises
        `DuplicateRelationKind`: replacing a relation would silently change
        what an existing kind means. This registry is left unchanged.
        """

        return type(self)((*self._relations.values(), *relations), installed=self._installed)

    def names(self) -> tuple[str, ...]:
        """The in-code and installed kinds, sorted, read without importing anything."""

        return tuple(sorted({*self._relations, *self._installed}))

    def route(self, kind: str) -> Relation[Any, Any, Any] | Pending | Unclassified:
        """The relation for `kind`, else `Pending` or `Unclassified`.

        An installed kind is imported and validated on every call. A failure
        concerns that kind only: `DuplicateEntryPointError` when several
        installed rows declare it, `EntryPointLoadError` when its import
        raises, and `EntryPointTargetError` when the target is a class, does
        not meet the `Relation` contract, or has another kind.
        """

        relation = self._relations.get(kind)
        if relation is not None:
            return relation
        rows = self._installed.get(kind, ())
        if rows:
            ref, target = load(rows)
            return _check_target(kind, ref, target)
        if kind in PENDING_KINDS:
            return Pending(kind=kind)
        return Unclassified(kind=kind)
