"""`AgentRegistry`: an agent name routes to exactly one installed factory, or a typed error."""

from __future__ import annotations

import json

import pytest

from aratest.claims import (
    DuplicateEntryPointError,
    EntryPointLoadError,
    EntryPointRef,
    EntryPointTargetError,
)
from aratest.experiments import AGENTS_GROUP, AgentRegistry, UnknownAgent


def _row(name: str, value: str, distribution: str = "agents-dist") -> EntryPointRef:
    return EntryPointRef(group=AGENTS_GROUP, name=name, value=value, distribution=distribution)


_REGISTRY = AgentRegistry(
    {
        "callable": (_row("callable", "json:dumps"),),
        "twice": (_row("twice", "json:dumps", "a"), _row("twice", "json:loads", "b")),
        "broken": (_row("broken", "aratest_no_such_module_for_agents:create"),),
        "constant": (_row("constant", "json:__name__"),),
    }
)


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("missing", UnknownAgent),
        ("twice", DuplicateEntryPointError),
        ("broken", EntryPointLoadError),
        ("constant", EntryPointTargetError),
    ],
)
def test_an_agent_that_cannot_be_routed_raises_its_typed_error(
    name: str, error: type[Exception]
) -> None:
    with pytest.raises(error):
        _REGISTRY.factory(name)


def test_a_single_callable_row_is_the_factory_and_its_ref_needs_no_import() -> None:
    assert _REGISTRY.factory("callable") is json.dumps
    assert _REGISTRY.ref("broken").value == "aratest_no_such_module_for_agents:create"
