"""The relation source digest identifies exactly the module names and source bytes it frames.

The encoder is fed inline names and source bytes. Discovering the closure of
an actual installed relation, and observing drift when its source changes,
are real editable and wheel installation smoke gates; no importable test
package is manufactured here.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aratest.claims import RelationDigestError, relation_source_digest
from aratest.claims._source_digest import _encode_sources

_NAMES = st.text(min_size=1, max_size=12)
_SOURCES = st.binary(max_size=24)
_CLOSURES = st.dictionaries(_NAMES, _SOURCES, min_size=1, max_size=6)


@given(closure=_CLOSURES, data=st.data())
def test_the_digest_does_not_depend_on_enumeration_order(
    closure: dict[str, bytes], data: st.DataObject
) -> None:
    entries = list(closure.items())
    shuffled = data.draw(st.permutations(entries))

    assert _encode_sources(shuffled) == _encode_sources(entries)


@given(closure=_CLOSURES, data=st.data())
def test_changing_a_module_source_changes_the_digest(
    closure: dict[str, bytes], data: st.DataObject
) -> None:
    name = data.draw(st.sampled_from(sorted(closure)))
    changed = data.draw(_SOURCES.filter(lambda source: source != closure[name]))

    assert _encode_sources({**closure, name: changed}.items()) != _encode_sources(closure.items())


@given(closure=_CLOSURES, data=st.data())
def test_renaming_adding_or_removing_a_module_changes_the_digest(
    closure: dict[str, bytes], data: st.DataObject
) -> None:
    name = data.draw(st.sampled_from(sorted(closure)))
    new_name = data.draw(_NAMES.filter(lambda candidate: candidate not in closure))
    renamed = {new_name if key == name else key: value for key, value in closure.items()}
    added = {**closure, new_name: closure[name]}
    removed = {key: value for key, value in closure.items() if key != name}

    original = _encode_sources(closure.items())
    for other in (renamed, added, removed):
        assert _encode_sources(other.items()) != original


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ([("a", b"bc")], [("ab", b"c")]),
        ([("a", b""), ("b", b"")], [("ab", b"")]),
        ([("a", b"b")], [("a", b""), ("b", b"")]),
        ([("a.b", b"x")], [("a", b""), ("a.b", b"x")]),
    ],
    ids=["name-source-boundary", "two-names-as-one", "source-as-name", "parent-entry"],
)
def test_ambiguous_concatenations_have_distinct_digests(
    first: list[tuple[str, bytes]], second: list[tuple[str, bytes]]
) -> None:
    assert _encode_sources(first) != _encode_sources(second)


@given(name=_NAMES, first=_SOURCES, second=_SOURCES)
def test_a_module_named_twice_is_refused(name: str, first: bytes, second: bytes) -> None:
    with pytest.raises(ValueError):
        _encode_sources([(name, first), (name, second)])


def test_an_object_without_python_source_has_no_digest() -> None:
    with pytest.raises(RelationDigestError) as raised:
        relation_source_digest(object())

    assert raised.value.module == "builtins"


def test_a_relation_defined_in_main_has_no_digest() -> None:
    script = textwrap.dedent(
        """
        from aratest.claims import RelationDigestError, relation_source_digest

        class Defined:
            pass

        try:
            relation_source_digest(Defined())
        except RelationDigestError as err:
            print(err.module)
        """
    )
    completed = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )

    assert completed.stdout.strip() == "__main__"
