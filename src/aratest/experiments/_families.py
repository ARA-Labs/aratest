"""The family registry: find an experiment family by ID and version.

Installed families register under the `aratest.families` entry-point group,
with the family ID as the entry name and an `ExperimentFamily` instance as the
target. Discovery reads metadata only; a family is imported when it is asked
for.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Final

from aratest._entry_points import EntryPointRef, EntryPointTargetError, discover, load
from aratest.experiments._schemas import ExperimentFamily

FAMILY_ENTRY_POINT_GROUP: Final[str] = "aratest.families"
"""The entry-point group installed experiment families register under."""


class UnknownFamily(LookupError):
    """No family with this ID is given in code or installed."""

    def __init__(self, family_id: str, known: Iterable[str]) -> None:
        names = ", ".join(sorted(known)) or "none"
        super().__init__(f"no experiment family {family_id!r} is available (known: {names})")
        self.family_id = family_id


class FamilyVersionMismatch(LookupError):
    """The family is available, but at another version than the one requested."""

    def __init__(self, family_id: str, requested: str, installed: str) -> None:
        super().__init__(
            f"experiment family {family_id!r} version {requested!r} was requested, "
            f"but version {installed!r} is available"
        )
        self.family_id = family_id
        self.requested = requested
        self.installed = installed


class DuplicateFamily(ValueError):
    """A family ID is given twice, or given in code over an installed family."""


def _check_target(family_id: str, ref: EntryPointRef, target: object) -> ExperimentFamily:
    """`target` when it is an `ExperimentFamily` whose ID is `family_id`, its entry name."""

    if not isinstance(target, ExperimentFamily):
        raise EntryPointTargetError(
            ref, f"the target is a {type(target).__qualname__}, not an ExperimentFamily"
        )
    if target.family_id != family_id:
        raise EntryPointTargetError(
            ref,
            f"the target has family_id {target.family_id!r}, but its entry name is {family_id!r}",
        )
    return target


class FamilyRegistry:
    """The experiment families available to build requests from, fixed after construction.

    A registry holds families given in code and `installed` entry-point
    metadata, which `default()` reads from the `aratest.families` group.
    An installed family is imported only when `get` asks for it. A family ID
    is never given twice: two in-code families, or an in-code family for an
    installed ID, raise `DuplicateFamily`.
    """

    __slots__ = ("_families", "_installed")

    _families: Mapping[str, ExperimentFamily]
    _installed: Mapping[str, tuple[EntryPointRef, ...]]

    def __init__(
        self,
        families: Iterable[ExperimentFamily] = (),
        *,
        installed: Mapping[str, tuple[EntryPointRef, ...]] | None = None,
    ) -> None:
        """Register `families` beside the `installed` entry-point rows, keyed by family ID."""

        snapshot = MappingProxyType(dict(installed or {}))
        table: dict[str, ExperimentFamily] = {}
        for family in families:
            if not isinstance(family, ExperimentFamily):
                raise TypeError(f"{type(family).__qualname__} is not an ExperimentFamily")
            family_id = family.family_id
            if family_id in table:
                raise DuplicateFamily(f"family {family_id!r} is given twice")
            if snapshot.get(family_id):
                raise DuplicateFamily(
                    f"family {family_id!r} is installed and cannot be given again in code"
                )
            table[family_id] = family
        object.__setattr__(self, "_families", MappingProxyType(table))
        object.__setattr__(self, "_installed", snapshot)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("a FamilyRegistry cannot be changed; use with_(...)")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a FamilyRegistry cannot be changed; use with_(...)")

    @classmethod
    def default(cls) -> FamilyRegistry:
        """The families installed under the `aratest.families` group; nothing is imported."""

        return cls((), installed=discover(FAMILY_ENTRY_POINT_GROUP))

    def with_(self, *families: ExperimentFamily) -> FamilyRegistry:
        """A new registry holding this one's families and installed rows, and `families`.

        A family ID already present raises `DuplicateFamily`; this registry is
        left unchanged.
        """

        return type(self)((*self._families.values(), *families), installed=self._installed)

    def names(self) -> tuple[str, ...]:
        """The in-code and installed family IDs, sorted, read without importing anything."""

        return tuple(sorted({*self._families, *self._installed}))

    def get(self, family_id: str, version: str) -> ExperimentFamily:
        """The family `family_id` at `version`, importing only that family when installed.

        Raise `UnknownFamily` when no family has the ID, and
        `FamilyVersionMismatch` when it has another version. An installed
        family also raises `DuplicateEntryPointError` when several rows
        declare it, `EntryPointLoadError` when its import raises, and
        `EntryPointTargetError` when the target is not an `ExperimentFamily`
        or has another `family_id` than its entry name.
        """

        family = self._families.get(family_id)
        if family is None:
            rows = self._installed.get(family_id, ())
            if not rows:
                raise UnknownFamily(family_id, self.names())
            ref, target = load(rows)
            family = _check_target(family_id, ref, target)
        if family.version != version:
            raise FamilyVersionMismatch(family_id, version, family.version)
        return family
