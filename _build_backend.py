"""PEP 517 backend that exposes only the supported wheel targets."""

from __future__ import annotations

from collections.abc import Mapping

from hatchling import build as _hatchling

build_editable = _hatchling.build_editable
build_wheel = _hatchling.build_wheel
get_requires_for_build_editable = _hatchling.get_requires_for_build_editable
get_requires_for_build_wheel = _hatchling.get_requires_for_build_wheel
prepare_metadata_for_build_editable = _hatchling.prepare_metadata_for_build_editable
prepare_metadata_for_build_wheel = _hatchling.prepare_metadata_for_build_wheel


def get_requires_for_build_sdist(
    config_settings: Mapping[str, object] | None = None,
) -> list[str]:
    """Declare no extra requirements for the deliberately rejected target."""
    del config_settings
    return []


def build_sdist(
    sdist_directory: str,
    config_settings: Mapping[str, object] | None = None,
) -> str:
    """Reject the unsupported target instead of emitting a broken archive."""
    del sdist_directory, config_settings
    raise RuntimeError(
        "source distributions are not supported; build the development wheel with --wheel"
    )
