"""The registry routes a kind to a relation, `Pending`, or `Unclassified`.

Duplicate-kind rejection, explicit registration against an installed row, and
preservation of the original registry under `with_` use the reported catalog
relations; no stand-in relation is registered here.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from aratest.catalog.reported import COMPARATIVE, CONSISTENCY
from aratest.claims import (
    PENDING_KINDS,
    RELATION_ENTRY_POINT_GROUP,
    DuplicateRelationKind,
    EntryPointRef,
    Pending,
    RelationContractError,
    RelationRegistry,
    Unclassified,
)

_UNKNOWN_KINDS = st.text(min_size=1, max_size=16).filter(
    lambda kind: (
        kind.strip() != ""
        and kind not in PENDING_KINDS
        and kind not in RelationRegistry.default().names()
    )
)


@pytest.mark.parametrize("kind", sorted(PENDING_KINDS))
def test_a_pending_kind_routes_to_pending(kind: str) -> None:
    assert RelationRegistry.default().route(kind) == Pending(kind=kind)


@given(kind=_UNKNOWN_KINDS)
def test_an_unknown_kind_routes_to_unclassified(kind: str) -> None:
    assert RelationRegistry.default().route(kind) == Unclassified(kind=kind)


class _Domain(BaseModel):
    pass


@pytest.mark.parametrize(
    "candidate",
    [
        object(),
        "consistency",
        _Domain(),
    ],
    ids=["object", "kind-name", "model-instance"],
)
def test_an_object_without_the_relation_contract_is_refused(candidate: Any) -> None:
    with pytest.raises(RelationContractError):
        RelationRegistry([candidate])
    with pytest.raises(RelationContractError):
        RelationRegistry.default().with_(candidate)


def test_with_adds_relations_without_changing_the_original_and_never_repeats_a_kind() -> None:
    registry = RelationRegistry([CONSISTENCY])
    extended = registry.with_(COMPARATIVE)

    assert registry.names() == ("consistency",)
    assert registry.route("comparative") == Unclassified(kind="comparative")
    assert extended.names() == ("comparative", "consistency")
    assert extended.route("comparative") is COMPARATIVE
    assert extended.route("consistency") is CONSISTENCY
    with pytest.raises(DuplicateRelationKind):
        RelationRegistry([CONSISTENCY, CONSISTENCY])
    with pytest.raises(DuplicateRelationKind):
        extended.with_(CONSISTENCY)


def test_an_installed_catalog_row_routes_to_its_relation_and_blocks_a_second_registration() -> None:
    row = EntryPointRef(
        RELATION_ENTRY_POINT_GROUP,
        "consistency",
        "aratest.catalog.reported:CONSISTENCY",
        "aratest",
    )
    registry = RelationRegistry(installed={"consistency": (row,)})

    assert registry.route("consistency") is CONSISTENCY
    with pytest.raises(DuplicateRelationKind):
        registry.with_(CONSISTENCY)
    with pytest.raises(DuplicateRelationKind):
        RelationRegistry([CONSISTENCY], installed={"consistency": (row,)})
