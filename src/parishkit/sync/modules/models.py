"""Module config, its revisions, and each module's state (modules spec, Storage)."""

from django.db import models
from django.utils import timezone

# Who a system-made revision (the first one, a config upgrade) is by.
SYSTEM = "system"


class ModuleState(models.Model):
    """Whether a module is on, and how its last config upgrade went.

    A module starts off: an administrator turns it on once its settings
    and credentials are ready. ``upgrade_error`` is the plain reason the
    last startup upgrade failed (empty when it succeeded);
    ``upgrade_failed_in_update`` means it failed during an update, which
    fails the health check so the updater rolls back.
    """

    module = models.CharField(max_length=50, unique=True)
    enabled = models.BooleanField(default=False)
    upgrade_error = models.TextField(blank=True)
    upgrade_failed_in_update = models.BooleanField(default=False)


class ConfigRevision(models.Model):
    """One saved version of a module's whole config document.

    Revision numbers are shared by the whole module. ``touched`` records
    what changed from the previous revision: ``{"module": bool, "records":
    [ids]}``, so a record's History lists only the revisions that changed
    it and an out-of-date refusal can name who last saved that part.
    ``collections`` lists the document's collection keys under the schema
    it was written with, so an upgrade or revert knows exactly which old
    lists held records (never guessed from a list's shape).
    """

    KINDS = [
        ("create", "Created"),
        ("save", "Saved"),
        ("record", "Record saved"),
        ("bulk", "Bulk change"),
        ("undo", "Undo"),
        ("revert", "Revert"),
        ("upgrade", "Configuration upgrade"),
    ]

    module = models.CharField(max_length=50)
    number = models.PositiveIntegerField()
    at = models.DateTimeField(default=timezone.now)
    actor = models.CharField(max_length=254)
    config_version = models.PositiveSmallIntegerField()
    document = models.JSONField()
    kind = models.CharField(max_length=10, choices=KINDS)
    summary = models.CharField(max_length=300, blank=True)
    touched = models.JSONField(default=dict)
    # No default: every writer must say which keys were collections.
    collections = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["module", "number"], name="sync_revision_number"
            )
        ]
        ordering = ["module", "-number"]

    def __str__(self):
        return f"{self.module} revision {self.number}"


class StateEntry(models.Model):
    """One value in a module's key-value state store (not config)."""

    module = models.CharField(max_length=50)
    key = models.CharField(max_length=200)
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["module", "key"], name="sync_state_key")
        ]
