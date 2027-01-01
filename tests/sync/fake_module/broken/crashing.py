"""A module whose defaults crash while the manifest is checked."""

from pydantic import Field

from parishkit.sync.modules.manifest import Manifest
from parishkit.sync.modules.schema import ConfigModel

from .. import SYNC_JOB


def crash() -> str:
    """A default factory that fails (its text must never be shown)."""
    raise RuntimeError("synthetic-private-value")


class Crashing(ConfigModel):
    """A model whose default cannot be built."""

    label: str = Field(default_factory=crash, title="Label")


MANIFEST = Manifest(
    name="crashing-module",
    title="Crashing module",
    version="1.0.0",
    description="Its defaults crash.",
    config_model=Crashing,
    jobs=(SYNC_JOB,),
)
