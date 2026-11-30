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


class CoreSettings(models.Model):
    """The parish's core settings (one row).

    This slice holds the parish timezone (empty until someone saves one,
    so setup can tell a chosen zone from none; ``zone`` reads it with the
    UTC fallback), whether first-run setup has finished, and log
    retention's limits (#2215), which ``full_clean`` validates (the size
    cap has a floor). The issues that own the other core settings
    (notifications, mail, updates, concurrency) add their fields here in
    their own migrations.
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

    @classmethod
    def load(cls) -> "CoreSettings":
        """Return the settings row, creating it with defaults if needed."""
        row, _ = cls.objects.get_or_create(pk=1)
        return row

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
