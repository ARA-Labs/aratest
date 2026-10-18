"""Hatch metadata hook for the workspace's single version authority."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.metadata.plugin.interface import MetadataHookInterface
from packaging.version import InvalidVersion, Version

_VERSION_PLACEHOLDER = "{version}"


def _validate_version(value: str) -> str:
    try:
        parsed = Version(value)
    except InvalidVersion as error:
        raise ValueError(f"workspace version is not valid PEP 440: {value!r}") from error
    canonical = str(parsed)
    if canonical != value:
        raise ValueError(
            f"workspace version must use canonical PEP 440 spelling: "
            f"{value!r} normalizes to {canonical!r}"
        )
    return canonical


class CustomMetadataHook(MetadataHookInterface):
    """Read VERSION once and derive every dynamic lockstep metadata field."""

    def update(self, metadata: dict[str, Any]) -> None:
        configured_path = self.config.get("version-file")
        if not isinstance(configured_path, str) or not configured_path:
            raise ValueError("custom metadata hook requires a version-file path")
        version_path = (Path(self.root) / configured_path).resolve()
        version = _validate_version(version_path.read_text(encoding="utf-8").strip())
        metadata["version"] = version

        configured_dependencies = self.config.get("dependencies")
        if configured_dependencies is not None:
            metadata["dependencies"] = _pinned(configured_dependencies, version, "dependencies")

        configured_extras = self.config.get("optional-dependencies")
        if configured_extras is None:
            return
        if not isinstance(configured_extras, dict) or not all(
            isinstance(extra, str) and extra for extra in configured_extras
        ):
            raise ValueError(
                "custom metadata hook optional-dependencies must map extra names to lists"
            )
        metadata["optional-dependencies"] = {
            extra: _pinned(values, version, f"optional-dependencies.{extra}")
            for extra, values in configured_extras.items()
        }


def _pinned(configured: object, version: str, field: str) -> list[str]:
    if not isinstance(configured, list) or not all(
        isinstance(value, str) and value for value in configured
    ):
        raise ValueError(f"custom metadata hook {field} must be non-empty strings")
    return [value.replace(_VERSION_PLACEHOLDER, version) for value in configured]
