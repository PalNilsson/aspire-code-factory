"""Strict YAML reading: safe loader that rejects duplicate keys.

PyYAML's default silently keeps the last of two equal keys, which hides
mistakes in configuration files.
"""

from pathlib import Path
from typing import Any

import yaml


class YamlError(ValueError):
    """A file is not valid YAML for configuration purposes."""


class _StrictLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader: _StrictLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    result: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(  # pyright: ignore[reportUnknownMemberType]
            key_node, deep=True
        )
        if key in result:
            mark = key_node.start_mark
            raise YamlError(f"line {mark.line + 1}: duplicate key {key!r}")
        result[key] = loader.construct_object(  # pyright: ignore[reportUnknownMemberType]
            value_node, deep=True
        )
    return result


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def parse_yaml(text: str) -> Any:
    """Parse one YAML document strictly."""
    try:
        return yaml.load(text, Loader=_StrictLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as exc:
        raise YamlError(str(exc).replace("\n", " ")) from None


def read_yaml(path: Path) -> Any:
    return parse_yaml(path.read_text(encoding="utf-8"))


def split_front_matter(text: str) -> tuple[Any, str]:
    """Split a Markdown file into its YAML front matter and body."""
    if not text.startswith("---\n"):
        raise YamlError("missing front matter (the file must start with '---')")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise YamlError("front matter is not closed with '---'")
    return parse_yaml(text[4:end]), text[end + 5 :]
