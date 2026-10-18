"""Collision and precedence policy for relations declared in the `aratest.relations` group.

The rows here are inline installed-metadata values; no distribution is built
and no target is imported. Whether real installed relations load lazily, and
whether a broken one stays isolated, is checked against installed wheels, not
here. Shadowing an installed kind with an in-code relation is tested in
`test_relation_registry.py`.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aratest.claims import (
    PENDING_KINDS,
    RELATION_ENTRY_POINT_GROUP,
    DuplicateEntryPointError,
    EntryPointRef,
    Pending,
    RelationRegistry,
    Unclassified,
)

_DISTRIBUTIONS = st.sampled_from(["relations-a", "Relations_B", "relations.c", "aratest"])
_TARGETS = st.sampled_from(["no_such_relations.one:relation", "no_such_relations.two:relation"])
_KINDS = st.text(min_size=1, max_size=12).filter(lambda kind: kind.strip() != "")


def _rows(kind: str) -> st.SearchStrategy[list[EntryPointRef]]:
    row = st.builds(
        EntryPointRef,
        group=st.just(RELATION_ENTRY_POINT_GROUP),
        name=st.just(kind),
        value=_TARGETS,
        distribution=_DISTRIBUTIONS,
    )
    return st.lists(row, min_size=2, max_size=5)


@st.composite
def _colliding(draw: st.DrawFn) -> tuple[str, list[EntryPointRef], list[EntryPointRef]]:
    """A kind, several rows declaring it, and the same rows in another order."""

    kind = draw(_KINDS)
    rows = draw(_rows(kind))
    return kind, rows, draw(st.permutations(rows))


@given(case=_colliding())
def test_several_rows_for_one_kind_fail_routing_and_name_every_distribution(
    case: tuple[str, list[EntryPointRef], list[EntryPointRef]],
) -> None:
    """Rows from one distribution, or with one target, still collide; none is chosen."""

    kind, rows, reordered = case
    errors: list[DuplicateEntryPointError] = []
    for order in (rows, reordered):
        registry = RelationRegistry(installed={kind: tuple(order)})
        with pytest.raises(DuplicateEntryPointError) as raised:
            registry.route(kind)
        errors.append(raised.value)

    first, second = errors
    assert first.name == kind
    assert sorted(first.distributions) == sorted(row.distribution for row in rows)
    # The diagnostic does not depend on the order metadata was read in.
    assert (first.name, first.distributions) == (second.name, second.distributions)


@pytest.mark.parametrize("kind", [*sorted(PENDING_KINDS), "consistency"])
def test_an_installed_kind_takes_precedence_over_pending_and_survives_with(kind: str) -> None:
    rows = (
        EntryPointRef(RELATION_ENTRY_POINT_GROUP, kind, "no_such_relations:one", "relations-a"),
        EntryPointRef(RELATION_ENTRY_POINT_GROUP, kind, "no_such_relations:one", "relations-a"),
    )
    registry = RelationRegistry(installed={kind: rows})
    for candidate in (registry, registry.with_()):
        assert kind in candidate.names()
        with pytest.raises(DuplicateEntryPointError):
            candidate.route(kind)


@given(kind=st.sampled_from(sorted(PENDING_KINDS)), other=_KINDS)
def test_a_colliding_kind_leaves_every_other_kind_routable(kind: str, other: str) -> None:
    rows = (
        EntryPointRef(RELATION_ENTRY_POINT_GROUP, other, "no_such_relations:one", "relations-a"),
        EntryPointRef(RELATION_ENTRY_POINT_GROUP, other, "no_such_relations:two", "relations-b"),
    )
    registry = RelationRegistry(installed={other: rows})
    if kind != other:
        assert registry.route(kind) == Pending(kind=kind)
    unknown = f"{other}-not-installed"
    if unknown not in PENDING_KINDS:
        assert registry.route(unknown) == Unclassified(kind=unknown)
