"""The planned modules' jobs, for the job runner's tests (#2214).

The ParishSoft download makes the data that Google Groups, the rosters and
both of Constant Contact's jobs read; the calendars need none.
"""

import dataclasses
from datetime import UTC, datetime

from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import JobSetting, Kind, Run, State, Step
from parishkit.sync.modules.models import ModuleState

from .fake_module.planned import DOWNLOAD as DOWNLOAD_MODULE
from .fake_module.planned import GROUPS as GROUPS_MODULE
from .fake_module.planned import PATHS

DOWNLOAD = JobKey("parishsoft", "sync")
GROUPS = JobKey("google-groups", "sync")
ROSTERS = JobKey("rosters", "sync")
CALENDARS = JobKey("calendars", "sync")
CONTACTS = JobKey("constant-contact", "sync")
REPORT = JobKey("constant-contact", "unsubscribed-report")
EVERY = [DOWNLOAD, GROUPS, ROSTERS, CALENDARS, CONTACTS, REPORT]
# A Monday, 7:02 in New York: an hour's time that came at 7:00 is on time.
NOW = datetime(2027, 1, 4, 12, 2, tzinfo=UTC)
# A producer that needs another's data, and a module that needs them both.
NAMES = dataclasses.replace(
    DOWNLOAD_MODULE, name="names", consumes=("parishsoft.core",), produces=("names",)
)
LABELS = dataclasses.replace(
    GROUPS_MODULE, name="labels", consumes=("names", "parishsoft.core")
)

# The producer in the middle, with two datasets.
PAIR = dataclasses.replace(NAMES, produces=("names", "nicknames"))

# One that needs only what the producer in the middle makes.
FAR = dataclasses.replace(LABELS, name="labels", consumes=("names",))


def install_chain(settings, last="LABELS", middle="NAMES"):
    """Install that chain in place of the planned modules, all on and due
    hourly. The last module is listed first."""
    here = f"{__name__}."
    settings.SYNC_MODULES = [f"{here}{last}", f"{here}{middle}", PATHS[0]]
    for module in ("labels", "names", "parishsoft"):
        ModuleState.objects.create(module=module, enabled=True)
    return [DOWNLOAD, JobKey("names", "sync"), JobKey("labels", "sync")]


def turn_on(*keys, schedule="every 1h"):
    """Turn these jobs on, with a schedule but for the download, and every
    other one off."""
    for module in {key.module for key in EVERY}:
        ModuleState.objects.update_or_create(
            module=module, defaults={"enabled": module in {k.module for k in keys}}
        )
    for key in EVERY:
        given = "" if key == DOWNLOAD else schedule
        setting(key, enabled=key in keys, schedule=given)


def setting(key, **values):
    """Change one job's settings."""
    JobSetting.objects.update_or_create(module=key.module, job=key.job, defaults=values)


def planted(key, state=State.RUNNING, *, kind=Kind.MANUAL, **values):
    """A run of one step, written directly."""
    run = Run.objects.create(kind=kind, queued_at=NOW)
    return Step.objects.create(
        run=run,
        position=1,
        module=key.module,
        job=key.job,
        asked=True,
        preview=kind == Kind.PREVIEW,
        state=state,
        **values,
    )
