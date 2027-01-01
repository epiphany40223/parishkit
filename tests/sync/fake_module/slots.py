"""Made-up modules that declare credential slots (#2213, the Credentials page).

Their data is fake. Tests list them with ``settings.SYNC_MODULES = PATHS``.
"""

from parishkit.sync.modules.manifest import Manifest
from parishkit.sync.modules.schema import ConfigModel
from parishkit.sync.secrets.slots import Slot

from . import SYNC_JOB

PATHS = ["sync.fake_module.slots.GROUPS", "sync.fake_module.slots.CONTACT"]


class Empty(ConfigModel):
    """No settings at all."""


GROUPS = Manifest(
    name="groups",
    title="Google Groups",
    version="1.0",
    description="Keeps Google Groups in step (made up).",
    config_model=Empty,
    credentials={
        "google.directory": Slot(("google_service_account",), "Google directory"),
        "slack": Slot(("slack_token",), "Slack alerts", required=False),
    },
    jobs=(SYNC_JOB,),
)

CONTACT = Manifest(
    name="contact",
    title="Constant Contact",
    version="1.0",
    description="Keeps Constant Contact lists in step (made up).",
    config_model=Empty,
    credentials={"constant_contact": Slot(("oauth",), "Constant Contact")},
    jobs=(SYNC_JOB,),
)
