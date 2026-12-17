"""Factory configuration: the ``factory.yaml`` schema and the directory loader."""

import json

from aspire_cf.config.loader import Factory, FactoryConfigError, Worker, load_factory
from aspire_cf.config.schema import SCHEMA_VERSION, FactoryConfig


def json_schema() -> str:
    """JSON Schema for ``factory.yaml``, for editor validation."""
    schema = FactoryConfig.model_json_schema(by_alias=True)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


__all__ = [
    "SCHEMA_VERSION",
    "Factory",
    "FactoryConfig",
    "FactoryConfigError",
    "Worker",
    "json_schema",
    "load_factory",
]
