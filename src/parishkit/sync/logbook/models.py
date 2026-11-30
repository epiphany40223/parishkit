"""The log table that ``SyncLogHandler``'s writer fills, and retention's tables.

Log rows are written with plain SQL by the writer (``logbook.writer``),
never through this model, so the column list there must match. Migration
0001 also creates the FTS5 index over ``message`` and ``fields`` and the
triggers that keep it in step. ``Lease`` and ``LogHealth`` belong to
retention (``logbook.retention``).
"""

from django.db import models

from .handler import SOURCES


class LogRecord(models.Model):
    """One log record: what happened, where, and its structured fields."""

    # The tail cursor: SQLite's AUTOINCREMENT never reuses an id.
    id = models.BigAutoField(primary_key=True)
    at = models.DateTimeField(db_index=True)
    level = models.PositiveSmallIntegerField()
    logger = models.CharField(max_length=200)
    # Empty when unknown.
    module = models.CharField(max_length=100, blank=True, default="")
    job = models.CharField(max_length=100, blank=True, default="")
    run = models.CharField(max_length=100, blank=True, default="")
    step = models.CharField(max_length=100, blank=True, default="")
    # Which process wrote it: web, scheduler, host or job.
    source = models.CharField(
        max_length=20, choices=[(source, source.title()) for source in SOURCES]
    )
    message = models.TextField()
    fields = models.JSONField(default=dict)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["module", "at"], name="sync_logs_module_at")]


class Lease(models.Model):
    """Which process may run a background job now (``logbook.lease``).

    One row per job (``retention``, ``reencrypt``); a row whose
    ``expires_at`` (POSIX seconds, wall clock, so every process on the
    host agrees) has passed is free for anyone to take.
    """

    name = models.CharField(max_length=50, primary_key=True)
    # host:pid:uuid of the holder (``lease.holder()``).
    holder = models.CharField(max_length=200)
    expires_at = models.FloatField()


class LogHealth(models.Model):
    """What the last retention pass found wrong, if anything (one row).

    ``findings`` maps each standing finding's code (``logbook.health``) to
    its measured numbers and ``since`` (when it started). Retention writes
    it; ``logbook.alerts()`` and ``/health`` only read it.
    """

    findings = models.JSONField(default=dict)
    checked_at = models.DateTimeField(null=True, blank=True)
