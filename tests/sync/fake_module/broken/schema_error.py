"""A module whose config class cannot be defined: Pydantic has no schema
for the field's type, so the import raises."""

from parishkit.sync.modules.schema import ConfigModel


class Opaque:
    """A type Pydantic cannot validate."""


class Broken(ConfigModel):
    """Defining this raises PydanticSchemaGenerationError."""

    thing: Opaque | None = None


MANIFEST = None  # never reached
