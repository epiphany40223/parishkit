"""Core settings shared by every Sync module (see the core spec's Settings)."""

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

# Log retention's limits (logging spec, Retention). The size cap covers the
# whole database file plus its write-ahead log; below the floor, routine
# non-log content would leave logs almost no room.
MIB = 1024 * 1024
DEFAULT_LOG_MAX_AGE_DAYS = 90
DEFAULT_LOG_SIZE_CAP_BYTES = 1024 * MIB
LOG_SIZE_CAP_FLOOR_BYTES = 100 * MIB
DEFAULT_AUDIT_MAX_AGE_DAYS = 730
# A hundred years: the longest age limit, so "keep forever" typed as a huge
# number never overflows a date (retention clamps to it as well).
MAX_AGE_DAYS = 36500
# How long an update waits for the jobs that run, in minutes (jobs spec, During
# an update). The updater knows these bounds too, in seconds (``/health``).
DEFAULT_DRAIN_MINUTES, DRAIN_FLOOR_MINUTES, MAX_DRAIN_MINUTES = 60, 10, 120
# The most jobs that can run at the same time (jobs spec, Concurrency).
MAX_CONCURRENT_RUNS = 3
# The name in front of the address that Sync's email comes from (providers spec,
# Mail).
DEFAULT_MAIL_SENDER_NAME, MAX_MAIL_SENDER_NAME = "ParishKit Sync", 70


class CoreSettings(models.Model):
    """The parish's core settings (one row).

    This slice holds the parish timezone (empty until someone saves one,
    so setup can tell a chosen zone from none; ``zone`` reads it with the
    UTC fallback), whether first-run setup has finished, the
    name that email is sent under (#2468), and two kinds of limits, which
    ``full_clean`` validates: log retention's (#2215) and the jobs' (#2214).
    The issues that own the other core settings (notifications, updates) add
    their fields here in their own migrations.
    """

    timezone = models.CharField(max_length=64, blank=True, default="")
    setup_finished_at = models.DateTimeField(null=True, blank=True)
    log_max_age_days = models.PositiveIntegerField(
        default=DEFAULT_LOG_MAX_AGE_DAYS,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_AGE_DAYS)],
    )
    log_size_cap_bytes = models.PositiveBigIntegerField(
        default=DEFAULT_LOG_SIZE_CAP_BYTES,
        validators=[MinValueValidator(LOG_SIZE_CAP_FLOOR_BYTES)],
    )
    audit_max_age_days = models.PositiveIntegerField(
        default=DEFAULT_AUDIT_MAX_AGE_DAYS,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_AGE_DAYS)],
    )
    drain_limit_minutes = models.PositiveIntegerField(
        default=DEFAULT_DRAIN_MINUTES,
        validators=[
            MinValueValidator(DRAIN_FLOOR_MINUTES),
            MaxValueValidator(MAX_DRAIN_MINUTES),
        ],
    )
    concurrent_runs = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_CONCURRENT_RUNS)],
    )
    # The one ParishSoft organization that is the parish's (#2219): whatever
    # reads ParishSoft first checks that the key opens this one. None until an
    # administrator has confirmed it. The name is what ParishSoft called it
    # then, for the pages alone.
    parishsoft_organization_id = models.PositiveBigIntegerField(null=True, blank=True)
    parishsoft_organization = models.CharField(max_length=500, blank=True, default="")
    # The mark (``slots.version``) of the key that ParishSoft last answered
    # for, so that the page can say that a new one hasn't been checked.
    parishsoft_checked_key = models.CharField(max_length=100, blank=True, default="")
    mail_sender_name = models.CharField(
        max_length=MAX_MAIL_SENDER_NAME, default=DEFAULT_MAIL_SENDER_NAME
    )

    @classmethod
    def load(cls) -> "CoreSettings":
        """Return the settings row, creating it with defaults if needed."""
        row, _ = cls.objects.get_or_create(pk=1)
        return row

    @classmethod
    def drain_limit(cls) -> int:
        """How long an update waits for the jobs that run, in seconds. This
        writes nothing, as ``/health`` asks it, and is always within the
        bounds: the updater takes nothing else."""
        saved = cls.objects.filter(pk=1).values_list("drain_limit_minutes", flat=True)
        minutes = saved.first() or DEFAULT_DRAIN_MINUTES
        return 60 * min(max(minutes, DRAIN_FLOOR_MINUTES), MAX_DRAIN_MINUTES)

    @classmethod
    def run_limit(cls) -> int:
        """How many jobs were chosen to run at the same time, always within the
        bounds (``jobs.limits.in_force`` has what the server allows). This
        writes nothing, as the scheduler asks it in every pass."""
        saved = cls.objects.filter(pk=1).values_list("concurrent_runs", flat=True)
        return min(max(saved.first() or 1, 1), MAX_CONCURRENT_RUNS)

    @property
    def zone(self) -> str:
        """The parish time zone, or UTC while none has been saved."""
        return self.timezone or "UTC"

    @classmethod
    def setup_finished(cls) -> bool:
        """Say whether first-run setup has finished (sign-in opens then)."""
        return cls.objects.filter(pk=1, setup_finished_at__isnull=False).exists()

    def finish_setup(self) -> None:
        """Record that first-run setup has finished, once."""
        if self.setup_finished_at is None:
            self.setup_finished_at = timezone.now()
            self.save(update_fields=["setup_finished_at"])

    def save(self, *args, **kwargs):
        """Always row 1: there is exactly one settings row."""
        self.pk = 1
        super().save(*args, **kwargs)
