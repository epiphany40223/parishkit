"""Every installed job with the values in force: its manifest's, or the
administrator's where one was set (jobs spec, Scheduling and Job control)."""

from dataclasses import dataclass, replace

from parishkit.sync.modules import registry
from parishkit.sync.modules.manifest import Job
from parishkit.sync.modules.models import ModuleState

from . import schedule
from .graph import JobKey
from .models import JobCrashes, JobSetting


@dataclass(frozen=True)
class Entry:
    """One job as it runs now. ``on`` needs its module on as well, and
    ``schedule`` is None for a job that makes a dataset. A ``paused`` job has
    crashed too often and runs only by hand."""

    title: str
    on: bool
    schedule: schedule.Schedule | None
    timeout: int
    stall_timeout: int
    paused: bool = False
    # It runs with nothing beside it (``models.JobCrashes``).
    alone: bool = False


def declared(module: str, job: str) -> Job | None:
    """The manifest's entry for a job, or None if it isn't installed."""
    try:
        jobs = registry.get(module).jobs
    except registry.UnknownModule:
        return None
    return next((found for found in jobs if found.name == job), None)


def entries() -> dict[JobKey, Entry]:
    """Every installed job, in the fixed order (``graph.every_job``).

    Settings of a job that is no longer installed are passed over.
    """
    enabled = set(
        ModuleState.objects.filter(enabled=True).values_list("module", flat=True)
    )
    settings = {JobKey(s.module, s.job): s for s in JobSetting.objects.all()}
    crashes = {JobKey(c.module, c.job): c for c in JobCrashes.objects.all()}
    paused = {key for key, row in crashes.items() if row.paused_at is not None}
    alone = {key for key, row in crashes.items() if row.alone}
    return {
        (key := JobKey(manifest.name, job.name)): replace(
            in_force(job, settings.get(key), manifest.name in enabled),
            paused=key in paused,
            alone=key in alone,
        )
        for manifest in registry.all()
        for job in manifest.jobs
    }


def in_force(job: Job, setting: JobSetting | None, module_on: bool) -> Entry:
    """One job's values. They were checked when saved, but an update can
    change the manifest under them, and that must not stop the scheduler:

    * a stored schedule this version can't read gives way to the manifest's,
      as does one of a job that no longer has any;
    * a stall timeout above the total is cut to it (PS-R-012).
    """
    setting = setting or JobSetting()
    if job.schedule is None:
        when = None
    else:
        try:
            when = schedule.parse(setting.schedule or job.schedule)
        except schedule.BadSchedule:
            when = schedule.parse(job.schedule)
    total = setting.timeout or job.timeout
    return Entry(
        title=job.title,
        on=module_on and setting.enabled is not False,
        schedule=when,
        timeout=total,
        stall_timeout=min(setting.stall_timeout or job.stall_timeout, total),
    )
