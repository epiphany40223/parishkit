"""The log table that ``SyncLogHandler``'s writer fills.

Rows are written with plain SQL by the writer (``logbook.writer``), never
through this model, so the column list there must match. Migration 0001
also creates the FTS5 index over ``message`` and ``fields`` and the
triggers that keep it in step.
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
