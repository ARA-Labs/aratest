"""Strict YAML loading shared by every trusted human-authored YAML input.

`load_unique_yaml` is the generic duplicate-key-rejecting safe loader.
PyYAML's default `SafeLoader` silently overwrites an earlier mapping key with a
later one at any depth; for trusted registries (the declared claim-scope β
sidecar, the framework's claim-test spec files) a duplicated key is an authoring
mistake that must fail loudly rather than silently discarding one entry.
"""

from __future__ import annotations

from typing import Any

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode
from yaml.resolver import BaseResolver

__all__ = ["load_unique_yaml"]


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """SafeLoader variant that rejects duplicate keys at every mapping depth."""


def _construct_unique_mapping(loader: _UniqueKeySafeLoader, node: MappingNode) -> dict[Any, Any]:
    """Construct one YAML mapping, failing instead of silently overwriting a key."""

    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=False)
        try:
            duplicate = key in mapping
        except TypeError as exc:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found an unhashable mapping key",
                key_node.start_mark,
            ) from exc
        if duplicate:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate mapping key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=False)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def load_unique_yaml(text: str) -> object:
    """Parse `text` as YAML, rejecting duplicate keys at every mapping depth.

    Returns the constructed document (``None`` for empty input). Raises
    `yaml.YAMLError` — `yaml.constructor.ConstructorError` for duplicate or
    unhashable keys — on any malformed input; callers that need path-qualified
    errors wrap it themselves.
    """

    return yaml.load(text, Loader=_UniqueKeySafeLoader)
