"""The Runs page's main states, made of rows written directly (#2214 task 8),
for its views' tests and its browser tests. Each function of ``STATES`` makes
one, with the planned modules installed (``conftest.planned``)."""

from datetime import timedelta

from django.utils import timezone

from parishkit.sync.jobs import queue
from parishkit.sync.jobs.models import JobCrashes, Kind, Run, State, Step
from parishkit.sync.jobs.protocol import Counts, Progress
from parishkit.sync.jobs.supervise import Live
from parishkit.sync.logbook.models import LogRecord
from parishkit.sync.modules.models import EntityName
from parishkit.sync.modules.references import Use

from .planned_jobs import CALENDARS, CONTACTS, DOWNLOAD, GROUPS, ROSTERS, turn_on
from .revisions import plant_revision

PAT = "pat@example.org"
LONG = "communications-and-records-coordinator@parish-office.example.org"
MIB = 2**20
ON = [DOWNLOAD, GROUPS, ROSTERS, CONTACTS]
PROGRESS = {
    "phase": "compare",
    "done": 38,
    "total": 102,
    "unit": "groups",
    "message": "Comparing the members of 102 groups",
}
REFUSED = "ParishSoft refused the API key. Replace it in Credentials."
COUNTS = {"added": 14, "removed": 3, "updated": 0, "unchanged": 21, "errors": 0}


class FakeLoop:
    """The scheduler as the pages see it: it starts nothing, and cancels in
    the rows alone. ``seen`` is what each running step says of itself."""

    def __init__(self):
        self.seen = {}
        self.woken = 0
        self.fails = False
        self.seconds_unsure = 0
        self.drains = None
        self.seconds_silent = 0

    def silent(self):
        """For how long it has made no pass."""
        return self.seconds_silent

    def unsure(self):
        """For how long it hasn't been able to use the database."""
        return self.seconds_unsure

    def drain_limit(self):
        """How long an update that it has seen waits."""
        return self.drains

    def live(self, step_id):
        """How a step is doing."""
        return self.seen.get(step_id, Live())

    def failing(self):
        """Whether it can't use the database."""
        return self.fails

    def wake(self):
        """Count that something was queued."""
        self.woken += 1

    def cancel(self, run, actor, *, unstarted=False):
        """Save the request."""
        return queue.cancel(run, actor, timezone.now(), unstarted=unstarted)


def run_of(*steps, ago=0, actor="", started=True, **values):
    """A run of steps, each (job, state, seconds it took, more values), that
    was asked for, and started, ``ago`` minutes before now."""
    at = timezone.now() - timedelta(minutes=ago)
    run = Run.objects.create(
        kind=Kind.MANUAL if actor else Kind.SCHEDULE,
        actor=actor,
        queued_at=at,
        started_at=at if started else None,
        **values,
    )
    for position, (key, state, seconds, more) in enumerate(steps, 1):
        ends = at + timedelta(seconds=seconds or 0)
        active = state in (State.QUEUED, State.RUNNING)
        Step.objects.create(
            run=run,
            position=position,
            module=key.module,
            job=key.job,
            state=state,
            started_at=at if seconds is not None else None,
            ended_at=None if active else ends,
            **{"asked": key != DOWNLOAD, "preview": False, **more},
        )
        at = ends
    return run


def ended(*steps, **values):
    """Such a run that has ended, with its outcome."""
    run = run_of(*steps, **values)
    run.ended_at = max(step.ended_at for step in run.steps.all())
    run.outcome = queue.outcome({step.state for step in run.steps.all()})
    run.save()
    return run


def logged(run, *lines, step=1, level=20):
    """Log lines of one step of a run, as its job logs them: one a second
    from the run's start, or now, once it has lines."""
    step = run.steps.get(position=step)
    begun = LogRecord.objects.filter(run=run.pk).exists()
    at = timezone.now() if begun else run.started_at
    for second, line in enumerate(lines):
        LogRecord.objects.create(
            at=at + timedelta(seconds=second),
            level=level,
            logger="job",
            module=step.module,
            job=step.job,
            run=run.pk,
            step=step.pk,
            source="job",
            message=line,
        )


def nothing(loop, settings):
    """No module is installed."""
    settings.SYNC_MODULES = []


def well(loop, settings):
    """Every job went well; one is off."""
    turn_on(*ON)
    done = {"peak_memory": 212 * MIB, "counts": COUNTS}
    ended((DOWNLOAD, "succeeded", 74, {}), (ROSTERS, "succeeded", 372, done), ago=190)
    ended((DOWNLOAD, "succeeded", 75, {}), (CONTACTS, "succeeded", 51, done), ago=100)
    return ended(
        (
            DOWNLOAD,
            "succeeded",
            77,
            {
                "peak_memory": 212 * MIB,
                "summary": "Downloaded 2,431 families and 6,812 members.",
            },
        ),
        (GROUPS, "succeeded", 96, {"peak_memory": 151 * MIB, "counts": COUNTS}),
        ago=42,
    )


def running(loop, settings):
    """A run is under way: one step is done, one runs and one waits."""
    well(loop, settings)
    run = run_of(
        (DOWNLOAD, "succeeded", 77, {"peak_memory": 212 * MIB}),
        (GROUPS, "running", 0, {"progress": PROGRESS, "counts": COUNTS}),
        (ROSTERS, "queued", None, {}),
        ago=3,
    )
    logged(run, "Asking ParishSoft for the families.", "Downloaded 2,431 families.")
    logged(run, "Asking Google for 102 groups.", step=2)
    logged(
        run, "lectors@example.org has an owner who is not a member.", step=2, level=30
    )
    logged(run, "Comparing the members of 102 groups.", step=2)
    step = run.steps.get(position=2)
    loop.seen[step.pk] = Live(
        progress=Progress(**PROGRESS),
        counts=Counts(**COUNTS),
        memory=148 * MIB,
        peak=150 * MIB,
        cpu=0.34,
    )
    return run


def waiting(loop, settings):
    """Another run is in line behind it."""
    running(loop, settings)
    return run_of(
        (DOWNLOAD, "queued", None, {}),
        (CONTACTS, "queued", None, {}),
        actor=PAT,
        started=False,
    )


def failed(loop, settings):
    """A download failed, so every job that needs its data was skipped."""
    well(loop, settings)
    run = failed_download(ago=12)
    logged(run, "Asking ParishSoft for the families.")
    logged(run, "ParishSoft answered 401 Unauthorized.", level=40)
    return run


def failed_download(**values):
    """That run."""
    skipped = {"reason": f"ParishSoft download failed: {REFUSED}"}
    return ended(
        (DOWNLOAD, "failed", 22, {"reason": REFUSED}),
        *((key, "skipped", None, skipped) for key in (GROUPS, ROSTERS, CONTACTS)),
        **values,
    )


def paused(loop, settings):
    """A job crashed three times in a row."""
    well(loop, settings)
    words = "It was stopped by the server, perhaps because memory ran out."
    died = {"reason": words}
    for ago in (130, 70, 10):
        run = ended(
            (DOWNLOAD, "succeeded", 70, {}), (ROSTERS, "failed", 41, died), ago=ago
        )
    JobCrashes.objects.create(
        module=ROSTERS.module, job=ROSTERS.job, crashes=3, paused_at=timezone.now()
    )
    return run


def cancelled(loop, settings):
    """A person asked to cancel the run that is under way."""
    run = running(loop, settings)
    queue.cancel(run, PAT, timezone.now())
    return run


def updating(loop, settings):
    """An update of Sync waits for the run that is under way, and another run
    for the update."""
    waiting(loop, settings)
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to version 1.4.0\n")


def past(loop, settings):
    """Many runs ended, in every way; the last one well."""
    turn_on(*ON)
    died = {"reason": "It was stopped by the server, perhaps because memory ran out."}
    slow = {"reason": "It took longer than its limit of 30 minutes, and was stopped."}
    done = {"peak_memory": 212 * MIB, "counts": COUNTS}
    fetched = (DOWNLOAD, "succeeded", 74, {"peak_memory": 198 * MIB})
    for number in range(60):
        # All of them before the runs of ``well``.
        ago = 30 * (67 - number)
        if number % 12 == 3:
            failed_download(ago=ago)
        elif number % 12 == 5:
            ended(fetched, (ROSTERS, "failed", 41, died), ago=ago)
        elif number % 12 == 7:
            ended(fetched, (CONTACTS, "timed_out", 1800, slow), ago=ago, actor=LONG)
        elif number % 12 == 11:
            ended(
                fetched,
                (GROUPS, "succeeded", 96, done),
                (ROSTERS, "skipped", None, {"reason": "It is paused."}),
                ago=ago,
            )
        elif number % 12 == 9:
            words = {"reason": f"{PAT} cancelled the run."}
            steps = ((key, "cancelled", None, words) for key in (DOWNLOAD, GROUPS))
            ended(*steps, ago=ago, actor=PAT, started=False, cancel_actor=PAT)
        else:
            ended(fetched, (GROUPS, "succeeded", 96, done), ago=ago)
    well(loop, settings)


def gone(loop, settings):
    """A rule of Google Groups uses a ministry that ParishSoft no longer
    shows, and the download failed."""
    failed(loop, settings)
    lectors = Use("ps_ministry", 4417)
    rule = {
        "id": "a" * 12,
        "group": "lectors",
        "enabled": True,
        "notify": "",
        "sources": [{"type": "ministries", "ministries": [lectors.id]}],
    }
    plant_revision(
        module=GROUPS.module,
        number=1,
        actor=PAT,
        config_version=1,
        document={"leader_roles": [], "rules": [rule]},
        kind="save",
        collections=["rules"],
    )
    now = timezone.now()
    at = {"registered_at": now, "answered_at": now}
    EntityName.objects.create(
        kind="google_group", key="lectors", name="lectors@example.org", **at
    )
    EntityName.objects.create(
        kind=lectors.kind, key=lectors.id, name="Lectors", missing_since=now, **at
    )


STATES = {
    each.__name__: each
    for each in (
        past,
        gone,
        nothing,
        well,
        running,
        waiting,
        failed,
        paused,
        cancelled,
        updating,
    )
}
OFF = CALENDARS
