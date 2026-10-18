"""The `aratest.agents` entry-point group, the factory each of its targets must be, and lookup.

An installed distribution offers an experiment agent by registering an
`AgentFactory` under `aratest.agents`. The `aratest` CLI never reads this
group (a lint rule in `aratest/cli/ruff.toml` enforces it); `dissclaimer`
looks agents up by name through `AgentRegistry`, which uses the shared
entry-point reader.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Final, Protocol, cast

from aratest._entry_points import (
    DuplicateEntryPointError,
    EntryPointRef,
    EntryPointTargetError,
    discover,
    load,
)
from aratest.experiments._agent import ExperimentAgent

AGENTS_GROUP: Final[str] = "aratest.agents"
"""The entry-point group whose targets are `AgentFactory` callables."""


class AgentFactory(Protocol):
    """Builds one configured `ExperimentAgent` from a plain configuration mapping.

    Each agent validates the mapping into its own Pydantic configuration
    model and raises before any execution when it is invalid.
    """

    def __call__(self, config: Mapping[str, object], /) -> ExperimentAgent:
        """Validate `config` and return an agent ready to `run` requests."""
        ...


class UnknownAgent(LookupError):
    """No agent with this name is installed under `aratest.agents`."""

    def __init__(self, name: str, known: Iterable[str]) -> None:
        names = ", ".join(sorted(known)) or "none"
        super().__init__(f"no experiment agent {name!r} is installed (installed: {names})")
        self.name = name


class AgentRegistry:
    """The experiment agents installed under `aratest.agents`, found by name.

    `default()` reads the group's metadata and imports nothing. `ref` names
    the one installed row of an agent without importing it; `factory`
    imports only that row's target. A name that several rows declare is
    refused, as for relations and families.
    """

    __slots__ = ("_installed",)

    _installed: Mapping[str, tuple[EntryPointRef, ...]]

    def __init__(self, installed: Mapping[str, tuple[EntryPointRef, ...]]) -> None:
        """Hold the `installed` entry-point rows, keyed by agent name."""

        object.__setattr__(self, "_installed", MappingProxyType(dict(installed)))

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("an AgentRegistry cannot be changed")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("an AgentRegistry cannot be changed")

    @classmethod
    def default(cls) -> AgentRegistry:
        """The agents installed under the `aratest.agents` group; nothing is imported."""

        return cls(discover(AGENTS_GROUP))

    def names(self) -> tuple[str, ...]:
        """The installed agent names, sorted, read without importing anything."""

        return tuple(sorted(self._installed))

    def ref(self, name: str) -> EntryPointRef:
        """The one installed row of agent `name`, without importing it.

        Raise `UnknownAgent` when no row declares the name, and
        `DuplicateEntryPointError` when several do.
        """

        rows = self._installed.get(name, ())
        if not rows:
            raise UnknownAgent(name, self._installed)
        if len(rows) > 1:
            raise DuplicateEntryPointError(rows)
        return rows[0]

    def factory(self, name: str) -> AgentFactory:
        """The `AgentFactory` of agent `name`, importing only its entry point.

        Raise what `ref` raises, `EntryPointLoadError` when the import
        raises, and `EntryPointTargetError` when the target is not callable.
        """

        ref, target = load((self.ref(name),))
        if not callable(target):
            raise EntryPointTargetError(
                ref, f"the target is a {type(target).__qualname__}, not an AgentFactory callable"
            )
        return cast(AgentFactory, target)
