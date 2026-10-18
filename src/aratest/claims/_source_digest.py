"""The relation source digest: a drift alarm over a relation's static import closure.

`relation_source_digest(relation)` hashes the source of the module defining
the relation's class and of every module it statically imports within the
same top-level package, with the package initializers that run on import.
Module names and source bytes determine the digest; installation paths,
timestamps, and the interpreter version do not, so a record survives a
reinstall or a Python upgrade.

The closure is conservative and static. Every import the module text names
is followed, at any depth and on any branch, except a branch guarded by
`typing.TYPE_CHECKING`. Dependencies outside the top-level package and
dynamic imports (`importlib.import_module`, `__import__`) are not covered.
The digest is therefore a drift warning, not proof that the same code runs
and not a security signature: a relation's `version` remains its
compatibility contract.

Modules are located through the import system's path-entry finders, one
package level at a time, so computing a digest imports nothing.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.machinery
import importlib.util
import os
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from _typeshed.importlib import PathEntryFinderProtocol

_FRAME: Final[bytes] = b"aratest-relation-source-v1\0"
"""The domain separator that starts every digest's hashed bytes."""

_TYPING_MODULE: Final[str] = "typing"
_TYPE_CHECKING: Final[str] = "TYPE_CHECKING"


class RelationDigestError(Exception):
    """A module in a relation's source closure cannot be located, read, or parsed.

    `module` names the module and `detail` says what failed. A relation
    whose class is defined in `__main__`, in a module without a `.py`
    source file, or outside any module on the import path has no digest.
    """

    def __init__(self, module: str, detail: str) -> None:
        super().__init__(f"cannot digest the source of module {module!r}: {detail}")
        self.module = module
        self.detail = detail


def _encode_sources(sources: Iterable[tuple[str, bytes]]) -> str:
    """The SHA-256 digest of `(module_name, source_bytes)` entries, as hex.

    Entries are sorted by name, so enumeration order does not matter. Each
    entry is framed as the length of the UTF-8 name, the name, and the
    fixed-size SHA-256 digest of the source, so no two different entry sets
    concatenate to the same bytes. Raise `ValueError` for a repeated name.
    """

    entries = sorted(sources, key=lambda entry: entry[0])
    digest = hashlib.sha256(_FRAME)
    previous: str | None = None
    for name, source in entries:
        if name == previous:
            raise ValueError(f"module {name!r} appears twice in the source closure")
        previous = name
        encoded = name.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
        digest.update(hashlib.sha256(source).digest())
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class _Located:
    """Where a module's source lives: a `.py` file, or nothing for a namespace package.

    `search` holds the package's submodule search locations, or `None` for
    a plain module.
    """

    source: Path | None
    search: tuple[str, ...] | None


def _parents(name: str) -> Iterator[str]:
    """Every package prefix of `name`, outermost first, then `name` itself."""

    parts = name.split(".")
    for end in range(1, len(parts) + 1):
        yield ".".join(parts[:end])


def _entry_finder(entry: str) -> PathEntryFinderProtocol | None:
    """The path-entry finder the import system would use for `entry`, if any.

    The finder comes from `sys.path_importer_cache` or, failing that, from
    the first `sys.path_hooks` hook that accepts the entry; a new finder is
    not cached.
    """

    path = entry or os.getcwd()
    if path in sys.path_importer_cache:
        return sys.path_importer_cache[path]
    for hook in sys.path_hooks:
        try:
            return hook(path)
        except ImportError:
            continue
    return None


class _Finder:
    """Locate modules of one top-level package without importing anything.

    This walks the path-entry finders one package level at a time, as
    `importlib.machinery.PathFinder` does, but collects the portions of a
    namespace package itself: `PathFinder` reads a namespace parent's path
    from `sys.modules`, which would require importing it.
    """

    __slots__ = ("_found",)

    def __init__(self) -> None:
        self._found: dict[str, _Located | None] = {}

    def find(self, name: str) -> _Located | None:
        """Where `name` lives, or `None` when no module of that name exists.

        Raise `RelationDigestError` for a module that exists without a `.py`
        source file.
        """

        if name in self._found:
            return self._found[name]
        parent, _, _ = name.rpartition(".")
        entries: Sequence[str]
        if parent:
            located_parent = self.find(parent)
            if located_parent is None or located_parent.search is None:
                self._found[name] = None
                return None
            entries = located_parent.search
        else:
            entries = tuple(sys.path)
        located = self._search(name, entries)
        self._found[name] = located
        return located

    @staticmethod
    def _search(name: str, entries: Sequence[str]) -> _Located | None:
        portions: list[str] = []
        for entry in entries:
            finder = _entry_finder(entry)
            if finder is None:
                continue
            try:
                spec = finder.find_spec(name)
            except (ImportError, OSError, ValueError) as err:
                raise RelationDigestError(name, f"the module cannot be located: {err}") from err
            if spec is None:
                continue
            if spec.loader is None:
                # A namespace package portion: keep looking for more portions,
                # or for a regular module or package, which takes precedence.
                portions.extend(spec.submodule_search_locations or ())
                continue
            return _located(name, spec)
        if portions:
            return _Located(source=None, search=tuple(portions))
        return None


def _located(name: str, spec: importlib.machinery.ModuleSpec) -> _Located:
    """The `.py` source file a loadable module spec names; raise for any other origin."""

    locations = spec.submodule_search_locations
    search = None if locations is None else tuple(locations)
    if spec.origin is None or not spec.has_location:
        raise RelationDigestError(name, f"the module has no source file (origin {spec.origin!r})")
    origin = Path(spec.origin)
    if origin.suffix != ".py":
        raise RelationDigestError(
            name, f"the module is loaded from {origin.name!r}, not from a .py source file"
        )
    return _Located(source=origin, search=search)


def _type_checking_guards(tree: ast.Module) -> tuple[frozenset[str], frozenset[str]]:
    """Names bound to `typing.TYPE_CHECKING`, and names bound to the `typing` module.

    A name counts only when an import is its sole binding in the module, so
    a local reassignment cannot make an ordinary condition look like a
    typing-only branch.
    """

    flags: set[str] = set()
    modules: set[str] = set()
    other: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound = alias.asname or alias.name
                if (
                    node.level == 0
                    and node.module == _TYPING_MODULE
                    and alias.name == _TYPE_CHECKING
                ):
                    flags.add(bound)
                else:
                    other.add(bound)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == _TYPING_MODULE:
                    modules.add(alias.asname or alias.name)
                else:
                    other.add(alias.asname or alias.name.partition(".")[0])
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            other.add(node.id)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            other.add(node.name)
        elif isinstance(node, ast.arg):
            other.add(node.arg)
        elif isinstance(node, ast.Global | ast.Nonlocal):
            other.update(node.names)
        elif (
            isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar)
            and node.name is not None
        ):
            other.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest is not None:
            other.add(node.rest)
    return frozenset(flags - other), frozenset(modules - other)


def _is_type_checking(test: ast.expr, flags: frozenset[str], modules: frozenset[str]) -> bool:
    """True when `test` is exactly `typing.TYPE_CHECKING`, under a name the module imported."""

    if isinstance(test, ast.Name):
        return test.id in flags
    return (
        isinstance(test, ast.Attribute)
        and test.attr == _TYPE_CHECKING
        and isinstance(test.value, ast.Name)
        and test.value.id in modules
    )


def _imports(tree: ast.Module) -> Iterator[ast.Import | ast.ImportFrom]:
    """Every import statement in `tree`, at any depth, outside typing-only branches.

    The body of `if TYPE_CHECKING:` is skipped and its `else` branch visited.
    """

    flags, modules = _type_checking_guards(tree)
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Import | ast.ImportFrom):
            yield node
            continue
        if isinstance(node, ast.If) and _is_type_checking(node.test, flags, modules):
            pending.extend(reversed(node.orelse))
            continue
        pending.extend(reversed(list(ast.iter_child_nodes(node))))


@dataclass(frozen=True, slots=True)
class _Wanted:
    """A module the closure needs: `required` unless it may be an imported attribute."""

    name: str
    required: bool


def _wanted_by(
    node: ast.Import | ast.ImportFrom, module: str, is_package: bool, boundary: str
) -> Iterator[_Wanted]:
    """The in-boundary modules one import statement executes or may name."""

    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name.partition(".")[0] == boundary:
                yield _Wanted(alias.name, required=True)
        return
    if node.level == 0:
        if node.module is None:
            return
        target = node.module
    else:
        package = module if is_package else module.rpartition(".")[0]
        relative = "." * node.level + (node.module or "")
        try:
            target = importlib.util.resolve_name(relative, package)
        except (ImportError, ValueError) as err:
            raise RelationDigestError(
                module, f"the relative import {relative!r} cannot be resolved: {err}"
            ) from err
    if target.partition(".")[0] != boundary:
        return
    yield _Wanted(target, required=True)
    for alias in node.names:
        if alias.name != "*":
            yield _Wanted(f"{target}.{alias.name}", required=False)


def _read(name: str, source: Path) -> bytes:
    try:
        return source.read_bytes()
    except OSError as err:
        raise RelationDigestError(name, f"the source file cannot be read: {err}") from err


def _parse(name: str, source: Path, text: bytes) -> ast.Module:
    try:
        return ast.parse(text, filename=str(source))
    except (SyntaxError, ValueError) as err:
        raise RelationDigestError(name, f"the source cannot be parsed: {err}") from err


def _source_closure(root: str) -> tuple[tuple[str, bytes], ...]:
    """The `(module_name, source_bytes)` entries of `root`'s static in-package import closure.

    The closure holds `root`, every package initializer above it, and every
    module of `root`'s top-level package that an import statement in the
    closure names, with that module's package initializers, transitively.
    Namespace packages contribute no entry, but their children are found.
    Entries are sorted by module name.

    Raise `RelationDigestError` when `root` is `__main__`, when it or an
    explicitly imported in-package module cannot be found, read, or parsed,
    or when one of them has no `.py` source.
    """

    if root == "__main__":
        raise RelationDigestError(
            root, "a relation defined in __main__ has no importable source; define it in a module"
        )
    boundary = root.partition(".")[0]
    finder = _Finder()
    sources: dict[str, bytes] = {}
    visited: set[str] = set()
    pending: list[_Wanted] = [_Wanted(name, required=True) for name in _parents(root)]
    while pending:
        wanted = pending.pop()
        if wanted.name in visited:
            continue
        located = finder.find(wanted.name)
        if located is None:
            if wanted.required:
                raise RelationDigestError(wanted.name, "the module cannot be found")
            continue
        visited.add(wanted.name)
        pending.extend(_Wanted(parent, required=True) for parent in _parents(wanted.name))
        if located.source is None:
            continue
        text = _read(wanted.name, located.source)
        sources[wanted.name] = text
        tree = _parse(wanted.name, located.source, text)
        is_package = located.search is not None
        for node in _imports(tree):
            pending.extend(_wanted_by(node, wanted.name, is_package, boundary))
    return tuple(sorted(sources.items()))


def relation_source_digest(relation: object) -> str:
    """The SHA-256 source digest of `relation`'s class module and its in-package import closure.

    The root is `type(relation).__module__`, and the closure stays within
    its top-level package (see `_source_closure`). Computing the digest
    imports nothing. Raise `RelationDigestError` when the relation has no
    importable `.py` source, such as a class defined in `__main__`.
    """

    return _encode_sources(_source_closure(type(relation).__module__))
