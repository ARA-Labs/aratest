"""Plugin commands from the `aratest.commands` entry-point group.

An installed distribution adds a top-level `aratest` command by registering a
`typer.Typer` app under `aratest.commands`; the entry name is the command
name. Installed means available: there is no selection step.

The group's names are read from installed metadata, and a plugin is imported
only when one of its commands runs. `aratest --help` lists a plugin command
through a placeholder built from metadata, so listing imports nothing.

`CommandIndex` admits entry names as commands. A name that a built-in command
already uses, or that is not a plain command name, is ignored with a warning.
Several registrations of one name are kept: the shared loader refuses to
choose between them when that command runs.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal

import typer
from typer.core import TyperCommand, TyperGroup
from typer.main import get_command

from aratest._entry_points import (
    DuplicateEntryPointError,
    EntryPointError,
    EntryPointLoadError,
    EntryPointMetadataError,
    EntryPointRef,
    EntryPointTargetError,
    discover,
    load,
)
from aratest.cli._exit import ERROR
from aratest.cli._output import error, warn

COMMANDS_GROUP: Final[str] = "aratest.commands"
"""The entry-point group whose rows add top-level `aratest` commands."""

INSTALL_HINTS: Final[Mapping[str, str]] = MappingProxyType({"continuous": "dissclaimer"})
"""First-party plugin commands, mapped to the distribution that provides each.

Data only: nothing imports the named distributions. A missing command listed
here fails with an install hint instead of "No such command".
"""

INSTALL_GUIDE: Final[str] = "https://github.com/ARA-Labs/aratest#packages"
"""How to install the plugins from GitHub. They are not on PyPI."""

type IgnoreReason = Literal["reserved for a built-in command", "not a valid command name"]
"""Why an `aratest.commands` row did not become a command."""


@dataclass(frozen=True, slots=True)
class CommandIndex:
    """The admitted plugin commands, and the rows that were skipped.

    `entries` maps each admitted command name to every row that declares it,
    so a name declared twice is still listed and fails when it runs.
    `ignored` holds each skipped row with the reason it was skipped.
    """

    entries: Mapping[str, tuple[EntryPointRef, ...]]
    ignored: tuple[tuple[EntryPointRef, IgnoreReason], ...]


def is_command_name(name: str) -> bool:
    """Whether `name` can be an `aratest` command: ASCII letters, digits, `-` and `_`.

    The first character must be a letter or a digit, so a name can never be
    read as an option.
    """

    return (
        name.isascii()
        and name[:1].isalnum()
        and all(character.isalnum() or character in "-_" for character in name)
    )


def admit_commands(
    discovered: Mapping[str, tuple[EntryPointRef, ...]], reserved: frozenset[str]
) -> CommandIndex:
    """Admit the discovered `aratest.commands` rows that may become commands.

    A reserved name (a built-in command) never becomes a plugin command, and
    neither does a name that fails `is_command_name`; every row of such a
    name is recorded in `ignored`. All other names are admitted with all of
    their rows.
    """

    entries: dict[str, tuple[EntryPointRef, ...]] = {}
    ignored: list[tuple[EntryPointRef, IgnoreReason]] = []
    for name, refs in discovered.items():
        reason: IgnoreReason | None = None
        if name in reserved:
            reason = "reserved for a built-in command"
        elif not is_command_name(name):
            reason = "not a valid command name"
        if reason is None:
            entries[name] = refs
        else:
            ignored.extend((ref, reason) for ref in refs)
    return CommandIndex(entries=MappingProxyType(entries), ignored=tuple(ignored))


def _shown(text: str) -> str:
    """`text` if it is safe to print, else a placeholder.

    Names come from installed metadata, which is not validated: only short
    printable ASCII without `[` is printed, so no control character or Rich
    markup reaches the terminal.
    """

    if 0 < len(text) <= 200 and text.isascii() and text.isprintable() and "[" not in text:
        return text
    return "<unprintable>"


def _distributions(refs: tuple[EntryPointRef, ...]) -> str:
    return ", ".join(_shown(ref.distribution) for ref in refs)


def _cause(failure: EntryPointError) -> str:
    """A sanitized description of `failure`: never its message or its cause's message.

    Exception text can carry paths, credentials, or control characters, so
    only exception type names and counts are shown.
    """

    if isinstance(failure, DuplicateEntryPointError):
        return f"it is registered {len(failure.distributions)} times"
    if isinstance(failure, EntryPointLoadError):
        cause = failure.__cause__
        name = _shown(type(cause).__name__) if cause is not None else "an unknown error"
        return f"importing it raised {name}"
    if isinstance(failure, EntryPointTargetError):
        return failure.detail
    return type(failure).__name__


def _load_command(name: str, refs: tuple[EntryPointRef, ...]) -> TyperCommand | TyperGroup:
    """Import the plugin command `name` and build its command object.

    Raises the shared loader's `EntryPointError` subclasses: several rows
    for the name, a target that fails to import, or a target that is not a
    `typer.Typer` app.
    """

    ref, target = load(refs)
    if not isinstance(target, typer.Typer):
        found = _shown(type(target).__name__)
        raise EntryPointTargetError(ref, f"expected a typer.Typer app, got {found}")
    try:
        command = get_command(target)
    except Exception as failure:
        raise EntryPointTargetError(
            ref, "typer could not build a command from the app"
        ) from failure
    if not isinstance(command, TyperCommand | TyperGroup):
        raise EntryPointTargetError(ref, "typer built an unexpected command type from the app")
    command.name = name
    return command


type _Resolved = tuple[str | None, TyperCommand | TyperGroup | None, list[str]]


class PluginCommandGroup(TyperGroup):
    """The `aratest` command group: its built-in commands plus the installed plugin commands.

    The built-in commands are the ones the app registers itself; their
    names are reserved. Plugin commands are discovered from metadata the
    first time the group lists or resolves a name that is not built in, and
    a plugin module is imported only by `resolve_command`, when its command
    runs. `test` and `replay` resolve without reading plugin metadata.

    Typer types these methods' context with its private vendored click
    `Context`; the group makes its contexts `typer.Context`, the public
    subclass, and its overrides accept that (hence the `override` ignores).
    """

    context_class = typer.Context
    _index: CommandIndex | None = None
    _metadata_error: EntryPointMetadataError | None = None

    def _commands_index(self) -> CommandIndex:
        if self._index is None:
            try:
                discovered = discover(COMMANDS_GROUP)
            except EntryPointMetadataError as failure:
                # Built-in commands keep working; a plugin name then fails
                # with this error instead of "No such command".
                self._metadata_error = failure
                discovered = MappingProxyType({})
                warn(
                    f"cannot read the {COMMANDS_GROUP!r} entry points: distribution "
                    f"{_shown(failure.distribution)} declares a malformed one"
                )
            self._index = admit_commands(discovered, frozenset(self.commands))
            for ref, reason in self._index.ignored:
                warn(
                    f"ignored plugin command {_shown(ref.name)!r} from "
                    f"{_shown(ref.distribution)}: {reason}"
                )
        return self._index

    def _builtin(self, ctx: typer.Context, args: list[str]) -> _Resolved:
        name, command, rest = super().resolve_command(ctx, args)
        if command is None or isinstance(command, TyperCommand | TyperGroup):
            return name, command, rest
        raise TypeError(f"command {name!r} was not built by typer")

    def list_commands(self, ctx: typer.Context) -> list[str]:  # type: ignore[override]
        return sorted({*self.commands, *self._commands_index().entries})

    def get_command(  # type: ignore[override]
        self, ctx: typer.Context, cmd_name: str
    ) -> TyperCommand | TyperGroup | None:
        builtin = self.commands.get(cmd_name)
        if isinstance(builtin, TyperCommand | TyperGroup):
            return builtin
        refs = self._commands_index().entries.get(cmd_name)
        if refs is None:
            return None
        # Help lists every command through `get_command`: answer with a
        # metadata-only placeholder so listing never imports the plugin.
        return TyperCommand(cmd_name, help=f"Provided by {_distributions(refs)}.")

    def resolve_command(  # type: ignore[override]
        self, ctx: typer.Context, args: list[str]
    ) -> _Resolved:
        name = args[0] if args else ""
        if name in self.commands:
            return self._builtin(ctx, args)
        refs = self._commands_index().entries.get(name)
        if refs is not None:
            try:
                return name, _load_command(name, refs), args[1:]
            except EntryPointError as failure:
                error(
                    f"plugin command {name!r} from {_distributions(refs)} "
                    f"could not be loaded: {_cause(failure)}"
                )
                raise typer.Exit(code=ERROR) from None
        if self._metadata_error is not None and is_command_name(name):
            error(
                f"cannot resolve {name!r}: distribution "
                f"{_shown(self._metadata_error.distribution)} declares a malformed "
                f"{COMMANDS_GROUP!r} entry point"
            )
            raise typer.Exit(code=ERROR)
        provider = INSTALL_HINTS.get(name)
        if provider is not None:
            ctx.fail(
                f"No such command {name!r}. It is provided by the {provider!r} plugin; "
                f"see {INSTALL_GUIDE}"
            )
        return self._builtin(ctx, args)
