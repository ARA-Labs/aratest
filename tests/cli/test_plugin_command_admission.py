"""Which `aratest.commands` rows may become `aratest` commands."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aratest._entry_points import EntryPointRef
from aratest.cli._plugins import admit_commands, is_command_name

BUILTINS: frozenset[str] = frozenset({"test", "replay"})


def _rows(name: str, distributions: list[str]) -> tuple[EntryPointRef, ...]:
    return tuple(
        EntryPointRef(
            group="aratest.commands", name=name, value="plugin:app", distribution=distribution
        )
        for distribution in distributions
    )


_names = st.one_of(
    st.sampled_from(sorted(BUILTINS)),
    st.text(alphabet="ab-_.0 :\t[é", min_size=1, max_size=8),
)
_distributions = st.lists(st.sampled_from(["one", "two"]), min_size=1, max_size=3)


@given(st.dictionaries(_names, _distributions, max_size=6))
def test_every_row_is_admitted_or_ignored_and_only_valid_free_names_become_commands(
    declared: dict[str, list[str]],
) -> None:
    discovered = {name: _rows(name, distributions) for name, distributions in declared.items()}

    index = admit_commands(discovered, BUILTINS)

    assert not set(index.entries) & BUILTINS
    assert all(is_command_name(name) for name in index.entries)
    for name, rows in discovered.items():
        ignored_rows = tuple(ref for ref, _ in index.ignored if ref.name == name)
        if name in BUILTINS or not is_command_name(name):
            assert name not in index.entries
            assert ignored_rows == rows
        else:
            assert index.entries[name] == rows
            assert ignored_rows == ()


@pytest.mark.parametrize(
    ("name", "admitted"),
    [
        ("continuous", True),
        ("run-2", True),
        ("a_b", True),
        ("9lives", True),
        ("-help", False),
        ("_private", False),
        ("two words", False),
        ("dotted.name", False),
        ("résumé", False),
        ("", False),
    ],
)
def test_command_names_are_ascii_words_that_cannot_read_as_options(
    name: str, admitted: bool
) -> None:
    assert is_command_name(name) is admitted
