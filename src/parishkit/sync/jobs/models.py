"""Each job's settings, and the runs with their steps (jobs spec, Model).

Times are UTC. No row holds a process ID, as nothing may signal a process
found in the database (PS-R-010), nor a secret: a step names its module, and
its child reads the credentials itself.

A module or job is stored by name, without a foreign key. So when one is no
longer installed, its settings are kept in case it comes back, as its config
is, and its runs stay in the history. Its queued steps are skipped and its
clock is dropped (``queue``).
"""

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q

from parishkit.sync.modules.manifest import MAX_TIMEOUT

from . import schedule

# A module's and a job's name (``manifest.NAME``).
NAME_LENGTH = 50


class State(models.TextChoices):
    """A step's state. Every one but the first two is an end."""

    QUEUED = "queued", "Queued"
    RUNNING = "running", "Running"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"
    TIMED_OUT = "timed_out", "Timed out"
    STALLED = "stalled", "Stalled"
    SKIPPED = "skipped", "Skipped"
    INTERRUPTED = "interrupted", "Interrupted"


ACTIVE = (State.QUEUED, State.RUNNING)
ENDS = tuple(state for state in State if state not in ACTIVE)


class Kind(models.TextChoices):
    """What started a run."""

    SCHEDULE = "schedule", "Schedule"
    MANUAL = "manual", "Run now"
    PREVIEW = "preview", "Preview"


class Cut(models.TextChoices):
    """Whether a job was interrupted since its clock was last settled."""

    NO = "no", "No"
    YES = "yes", "Yes"
    # And it may not be caught up: it waits for its next regular time.
    USED_UP = "used_up", "Its catch-up is used up"


def within_a_day(field: str) -> Q:
    """A timeout within PS-R-012's bounds, or not set."""
    return Q(**{f"{field}__isnull": True}) | Q(
        **{f"{field}__gte": 1, f"{field}__lte": MAX_TIMEOUT}
    )


class JobSetting(models.Model):
    """What an administrator changed for one job. Each field is empty until
    then, and the manifest's value is used (``catalog.entries``)."""

    module = models.CharField(max_length=NAME_LENGTH)
    job = models.CharField(max_length=NAME_LENGTH)
    enabled = models.BooleanField(null=True, blank=True)
    schedule = models.CharField(max_length=100, blank=True, default="")
    timeout = models.PositiveIntegerField(null=True, blank=True)
    stall_timeout = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["module", "job"], name="sync_job_setting"),
            models.CheckConstraint(
                condition=within_a_day("timeout"), name="sync_job_timeout"
            ),
            models.CheckConstraint(
                condition=within_a_day("stall_timeout"), name="sync_job_stall"
            ),
            models.CheckConstraint(
                condition=Q(timeout__isnull=True)
                | Q(stall_timeout__isnull=True)
                | Q(stall_timeout__lte=F("timeout")),
                name="sync_job_stall_in_timeout",
            ),
        ]

    def clean(self):
        """Hold the values to a manifest's own rules, each empty one taken
        from the manifest: a schedule Sync can read, and a stall timeout not
        above the total. The constraints above hold the bounds. A job the
        manifest gives no schedule can't be given one."""
        from . import catalog

        job = catalog.declared(self.module, self.job)
        if job is None:
            raise ValidationError("Sync has no such job.")
        if self.schedule:
            if job.schedule is None:
                raise ValidationError(
                    {"schedule": "This job runs when another job needs its data."}
                )
            try:
                schedule.parse(self.schedule)
            except schedule.BadSchedule as error:
                raise ValidationError({"schedule": str(error)}) from None
        total = job.timeout if self.timeout is None else self.timeout
        stall = job.stall_timeout if self.stall_timeout is None else self.stall_timeout
        if stall > total:
            raise ValidationError(
                {"stall_timeout": "The stall timeout can't be above the total timeout."}
            )


class JobClock(models.Model):
    """Up to when a job's schedule has been dealt with (``queue.due_jobs``).

    The scheduler's own record, apart from the administrator's settings. Only
    a job that is on and has a schedule has one, so a job turned off and on
    again starts afresh.
    ``schedule`` is the text it was counted under: a changed one starts
    afresh too. ``skips`` counts the turns skipped in a row. It is kept here
    because the runs themselves are deleted with the logs.

    ``alerted_at`` is when the job's skips last raised an alert, and
    ``unreported`` how many it has had since, in a row or not. A start or
    another schedule keeps both, so a job too slow for its schedule raises
    one alert a day, not one for every third turn.

    ``interrupted`` is what the next tick has to know of a run that was cut
    off (``queue.note_interruption``), which that run's own steps can't tell
    it once they are deleted.
    """

    module = models.CharField(max_length=NAME_LENGTH)
    job = models.CharField(max_length=NAME_LENGTH)
    schedule = models.CharField(max_length=100)
    settled_at = models.DateTimeField()
    skips = models.PositiveIntegerField(default=0)
    alerted_at = models.DateTimeField(null=True, blank=True)
    unreported = models.PositiveIntegerField(default=0)
    interrupted = models.CharField(max_length=10, choices=Cut.choices, default=Cut.NO)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["module", "job"], name="sync_job_clock")
        ]


class JobCrashes(models.Model):
    """How often in a row a job has crashed, and since when it is paused for
    that (``queue.count_crash``). A job without a row has not crashed since it
    last succeeded.

    ``alone``: Sync crashed while it ran beside others, so nobody knows which of
    them was the cause. It runs with nothing beside it until it succeeds.

    Apart from its clock, as a job that makes a dataset has none and a paused
    one loses its own, and from the administrator's settings.
    """

    module = models.CharField(max_length=NAME_LENGTH)
    job = models.CharField(max_length=NAME_LENGTH)
    crashes = models.PositiveIntegerField(default=0)
    paused_at = models.DateTimeField(null=True, blank=True)
    alone = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["module", "job"], name="sync_job_crashes")
        ]


class SharedCrash(models.Model):
    """A crash of Sync while several steps ran, in the last week
    (``queue.count_shared_crash``)."""

    at = models.DateTimeField()


class Run(models.Model):
    """One tick of the scheduler that had work, or one request by a person.

    Runs are served in the order of their ids, which never go back, as a
    clock can. ``actor`` is who asked, empty for the schedule. ``outcome`` is
    set when the last step ends (``queue.outcome``).
    """

    kind = models.CharField(max_length=10, choices=Kind.choices)
    actor = models.CharField(max_length=254, blank=True, default="")
    queued_at = models.DateTimeField()
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    # Who asked to cancel it, and when: saved before any step is told.
    cancel_actor = models.CharField(max_length=254, blank=True, default="")
    cancel_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(
        max_length=12,
        choices=[(state.value, state.label) for state in ENDS],
        blank=True,
        default="",
    )

    class Meta:
        # Ended runs are deleted by age; a queue's are found by having no end.
        indexes = [models.Index(fields=["ended_at"], name="sync_run_ended")]

    def __str__(self):
        return f"run {self.pk}"


class Step(models.Model):
    """One job in a run, which one child process does."""

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="steps")
    # Its place in the run, from 1: a producer is before its consumers.
    position = models.PositiveSmallIntegerField()
    module = models.CharField(max_length=NAME_LENGTH)
    job = models.CharField(max_length=NAME_LENGTH)
    # Due or asked for, rather than only added to make data for another.
    asked = models.BooleanField()
    # It runs because its job missed a time or was interrupted, not because
    # it was due just then. Cut off, it isn't caught up again.
    catch_up = models.BooleanField(default=False)
    # The run's kind again, because an index can't look at another table.
    preview = models.BooleanField()
    state = models.CharField(max_length=12, choices=State.choices)
    # Why it ended so, in words, unless it succeeded; then ``summary``, the
    # job's own words for what it did. Neither holds personal data: a reason
    # is copied to other steps, the log and alerts, and both stay with the
    # history.
    reason = models.TextField(blank=True, default="")
    summary = models.TextField(blank=True, default="")
    # The revision of the module's config the step reads, its newest as it
    # started; empty for a Preview's own module, which reads its
    # PreviewDocument.
    config_revision = models.PositiveIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    # The ``counts`` and the last ``progress`` event (Progress protocol).
    counts = models.JSONField(default=dict, blank=True)
    progress = models.JSONField(default=dict, blank=True)
    # The most memory it used, in bytes.
    peak_memory = models.PositiveBigIntegerField(null=True, blank=True)
    # Still ``running`` because KILL did not empty its group: the job stays
    # locked, but the concurrency slot is free (``queue.stick``).
    stuck = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "position"], name="sync_step_position"
            ),
            models.UniqueConstraint(
                fields=["run", "module", "job"], name="sync_step_job_once"
            ),
            # Behind the queue's own check (Never twice at once).
            models.UniqueConstraint(
                fields=["module", "job"],
                condition=Q(state="running", preview=False),
                name="sync_step_one_running",
            ),
        ]
        indexes = [
            models.Index(fields=["state"], name="sync_step_state"),
            models.Index(fields=["module", "job", "-id"], name="sync_step_latest"),
        ]


class PreviewDocument(models.Model):
    """The unsaved edits a Preview run reads in place of a saved revision.

    Deleted when the run ends (``queue``): never a revision, never kept.
    ``record`` is the id of the record edited, empty for the module's own
    settings.
    """

    run = models.OneToOneField(
        Run, on_delete=models.CASCADE, related_name="preview_document"
    )
    module = models.CharField(max_length=NAME_LENGTH)
    record = models.CharField(max_length=200, blank=True, default="")
    document = models.JSONField()
    # The module's, as it was asked for: an update can change what a document
    # means while the Preview waits.
    config_version = models.PositiveIntegerField(null=True, blank=True)


class PreviewResult(models.Model):
    """What a Preview of a record, or of a module's own settings (an empty
    ``record``), would do: one for each, the last that was asked for.

    It is made with the run, which says how it went, and names people, so it
    is deleted ``PREVIEW_RESULTS_KEPT`` after the run ended, and not shown
    after that (``previews.too_old``).
    """

    run = models.OneToOneField(
        Run, on_delete=models.CASCADE, related_name="preview_result"
    )
    module = models.CharField(max_length=NAME_LENGTH)
    record = models.CharField(max_length=200, blank=True, default="")
    # The revision that the edits were put in, and the mark of the result
    # (``modules.storage.Draft``).
    number = models.PositiveIntegerField()
    mark = models.CharField(max_length=64)
    # When a step of the run couldn't be stopped: from then on the run may have
    # no end until Sync is restarted, and the day is counted from here.
    stuck_at = models.DateTimeField(null=True, blank=True)
    # Each change as [what, whom, why], and how many more there were.
    changes = models.JSONField(default=list, blank=True)
    dropped = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["module", "record"], name="sync_preview_result"
            )
        ]
