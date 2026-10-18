"""The `aratest` checking, replay, authoring, and installed plugin commands.

Plugin commands come from the `aratest.commands` entry-point group and are
imported only when they run (`aratest.cli._plugins`). The names this app
registers itself are reserved.
"""

from __future__ import annotations

import typer

from aratest.cli._catalog_command import catalog_command
from aratest.cli._evidence_command import evidence_command
from aratest.cli._plugins import PluginCommandGroup
from aratest.cli._replay_command import replay_command
from aratest.cli._test_command import test_command
from aratest.cli._validate_command import validate_command

app = typer.Typer(
    cls=PluginCommandGroup,
    add_completion=False,
    help="Check the claims of Agent-Native Research Artifacts.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
app.command(name="test")(test_command)
app.command(name="replay")(replay_command)
app.command(name="catalog")(catalog_command)
app.command(name="evidence")(evidence_command)
app.command(name="validate")(validate_command)
