"""Shared error handling for read-only authoring commands."""

from collections.abc import Iterator
from contextlib import contextmanager

import typer

from aratest.claims import EntryPointError, RelationContractError, RelationDigestError
from aratest.cli import _exit
from aratest.cli._output import error


@contextmanager
def authoring_errors() -> Iterator[None]:
    """Use the CLI's input and installation error codes without hiding failures."""

    try:
        yield
    except (EntryPointError, RelationContractError, RelationDigestError) as err:
        error(f"a catalog entry cannot be loaded: {err}")
        raise typer.Exit(_exit.ERROR) from err
    except (OSError, ValueError) as err:
        error(str(err))
        raise typer.Exit(_exit.USAGE) from err
