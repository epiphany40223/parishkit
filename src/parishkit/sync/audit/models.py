"""The minimal, append-only audit table behind ``parishkit.sync.audit``."""

from django.db import models


class AuditRecord(models.Model):
    """One audit record. Rows are never changed; #2215 adds retention."""

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    action = models.CharField(max_length=100)
    actor = models.CharField(max_length=254, blank=True)
    target = models.CharField(max_length=254, blank=True)
    outcome = models.CharField(max_length=40)
    details = models.JSONField(default=dict)

    class Meta:
        ordering = ["-at", "-id"]

    def save(self, *args, **kwargs):
        """Insert only: the trail is append-only (logging spec, Audit)."""
        if self.pk is not None:
            raise ValueError("Audit records cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Refuse: only #2215's retention deletes audit records."""
        raise ValueError("Audit records cannot be deleted.")
