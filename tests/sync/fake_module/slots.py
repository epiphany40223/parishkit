"""Made-up modules that declare credential slots (#2213, the Credentials page).

``Manifest`` gains its ``credentials`` field with #2216's hooks slice; until
then these manifests add it in a subclass, which ``slots.declared`` reads
the same way. Their data is fake. Tests list them with
``settings.SYNC_MODULES = PATHS``.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from parishkit.sync.modules.manifest import Manifest
from parishkit.sync.modules.schema import ConfigModel
from parishkit.sync.secrets.slots import Slot

PATHS = ["sync.fake_module.slots.GROUPS", "sync.fake_module.slots.CONTACT"]


@dataclass(frozen=True)
class SlotManifest(Manifest):
    """A manifest with credential slots."""

    credentials: Mapping[str, Slot] = field(default_factory=dict)


class Empty(ConfigModel):
    """No settings at all."""


GROUPS = SlotManifest(
    name="groups",
    title="Google Groups",
    version="1.0",
    description="Keeps Google Groups in step (made up).",
    config_model=Empty,
    credentials={
        "google.directory": Slot(("google_service_account",), "Google directory"),
        "slack": Slot(("slack_token",), "Slack alerts", required=False),
    },
)

CONTACT = SlotManifest(
    name="contact",
    title="Constant Contact",
    version="1.0",
    description="Keeps Constant Contact lists in step (made up).",
    config_model=Empty,
    credentials={"constant_contact": Slot(("oauth",), "Constant Contact")},
)
