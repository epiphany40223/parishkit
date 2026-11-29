"""Core settings shared by every Sync module (see the core spec's Settings)."""

from django.db import models
from django.utils import timezone


class CoreSettings(models.Model):
    """The parish's core settings (one row).

    This slice holds the parish timezone (empty until someone saves one,
    so setup can tell a chosen zone from none; ``zone`` reads it with the
    UTC fallback) and whether first-run setup has finished. The issues that
    own the other core settings (notifications, mail, updates, retention,
    concurrency) add their fields here in their own migrations.
    """

    timezone = models.CharField(max_length=64, blank=True, default="")
    setup_finished_at = models.DateTimeField(null=True, blank=True)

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
