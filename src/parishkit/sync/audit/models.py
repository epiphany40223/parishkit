"""The append-only audit table behind ``parishkit.sync.audit``.

SQLite itself keeps the table append-only: migration 0002 adds
``BEFORE UPDATE`` and ``BEFORE DELETE`` triggers that refuse any change,
and a ``BEFORE INSERT`` trigger that refuses a replacing insert (``INSERT
OR REPLACE``), unless retention has opened the one-row gate
(``audit.retention_gate``), and a full-text index kept in step by
triggers. A later migration that makes Django rebuild this table
(SQLite's ``ALTER TABLE`` cannot, say, change a column) drops those
triggers with the old table, so it must create them again;
``tests/sync/test_audit.py`` fails if they are missing.
"""

from django.db import models


class AuditRecord(models.Model):
    """One audit record. Rows are never changed; only retention deletes."""

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    action = models.CharField(max_length=100)
    actor = models.CharField(max_length=254, blank=True)
    target = models.CharField(max_length=254, blank=True)
    outcome = models.CharField(max_length=40)
    details = models.JSONField(default=dict)
    # The module the action was about, for the Audit page's module filter;
    # empty when it was about none (a sign-in, a portal setting).
    module = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["module", "at"], name="sync_audit_module_at")]

    def save(self, *args, **kwargs):
        """Insert only: the trail is append-only (logging spec, Audit)."""
        if self.pk is not None:
            raise ValueError("Audit records cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Refuse: only retention deletes audit records, through the gate."""
        raise ValueError("Audit records cannot be deleted.")
