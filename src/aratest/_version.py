"""Installed aratest distribution version."""

from importlib.metadata import version

__version__: str = version("aratest")
WORKSPACE_VERSION: str = __version__

__all__ = ("WORKSPACE_VERSION", "__version__")
