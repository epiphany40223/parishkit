"""Module config, its revisions, and each module's state (modules spec, Storage)."""

from contextlib import contextmanager
from contextvars import ContextVar

from django.db import models
from django.utils import timezone

# Who a system-made revision (the first one, a config upgrade) is by.
SYSTEM = "system"

# Set while storage.new_revision saves a revision: the only time one may be
# created (ConfigRevision.save).
_PERSISTING: ContextVar[bool] = ContextVar("sync_revision_persisting", default=False)
# Set by tests that plant stored config as it might be found (an old
# version, damaged, changed in place): direct_writes_for_tests.
_TEST_WRITES: ContextVar[bool] = ContextVar("sync_revision_test_writes", default=False)


class RevisionWriteRefused(RuntimeError):
    """A revision written other than through ``storage.new_revision``."""


@contextmanager
def persisting():
    """Let the enclosed code create a revision: storage.new_revision only,
    which checks the document's shape first."""
    token = _PERSISTING.set(True)
    try:
        yield
    finally:
        _PERSISTING.reset(token)


@contextmanager
def direct_writes_for_tests():
    """TESTS ONLY: let the enclosed code create, change or update revisions
    directly, to plant stored config that Sync itself would never save
    (an old version, damaged, changed in place). tests/sync/revisions.py
    wraps it; the trip-wire test checks nothing in src uses it."""
    token = _TEST_WRITES.set(True)
    try:
        yield
    finally:
        _TEST_WRITES.reset(token)


def refused(what: str) -> RevisionWriteRefused:
    """The error for a revision written another way than new_revision."""
    return RevisionWriteRefused(
        f"Config revisions are append-only and saved only through "
        f"storage.new_revision: {what} is refused."
    )


class RevisionQuerySet(models.QuerySet):
    """Revisions' queries: reads only. Every bulk or in-place write (which
    would skip ConfigRevision.save's checks) raises; ``create`` goes
    through save, so it works only inside new_revision."""

    def update(self, **kwargs):
        """Refused (revisions are never changed), but for tests."""
        if not _TEST_WRITES.get():
            raise refused("update()")
        return super().update(**kwargs)

    def delete(self):
        """Refused: revisions are never deleted."""
        raise refused("delete()")

    def bulk_create(self, *args, **kwargs):
        """Refused: it skips save()."""
        raise refused("bulk_create()")

    def bulk_update(self, *args, **kwargs):
        """Refused: it skips save(), and revisions are never changed."""
        raise refused("bulk_update()")

    def get_or_create(self, *args, **kwargs):
        """Refused: a revision is made by new_revision alone."""
        raise refused("get_or_create()")

    def update_or_create(self, *args, **kwargs):
        """Refused: a revision is made by new_revision alone."""
        raise refused("update_or_create()")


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
        ("reset", "Reset to defaults"),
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

    objects = RevisionQuerySet.as_manager()

    def save(self, *args, **kwargs):
        """Save a NEW revision, inside storage.new_revision only (which
        checks its shape first): revisions are append-only, so saving one
        already stored is refused, as is any save elsewhere."""
        if _TEST_WRITES.get():
            return super().save(*args, **kwargs)
        if not _PERSISTING.get():
            raise refused("saving a revision outside storage.new_revision")
        if not self._state.adding or self.pk is not None:
            raise refused("changing a stored revision")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Refused: revisions are never deleted."""
        raise refused("delete()")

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


class EntityName(models.Model):
    """What an entity that config refers to is called (``names``).

    There is a row for each entity that any kept revision refers to, and
    none for another. ``kind`` is a key of ``references.KINDS`` and ``key``
    the ID as text, in the form its kind compares IDs by. ``name`` is the
    last name the service gave ("" until it has given one) and ``detail``
    a second line; ``previous_name`` the one before, until ``renamed_at``.
    Any of them, the ID too, may name a person, though Sync never reads
    members' names for this table.

    ``registered_at`` is when the row was made, and ``answered_at`` the time
    of the newest answer stored about the entity. ``seen_at`` is when the
    service last showed it, and ``missing_since`` when it was first found
    missing, or ``None``. ``told_at`` is when the administrators were told that
    it is missing, ``None`` again once it is found. ``unsure_at`` is when the
    service was last asked and gave no clear answer. The times of answers are
    when they were asked for.
    """

    kind = models.CharField(max_length=30)
    key = models.TextField()
    name = models.TextField(blank=True)
    detail = models.TextField(blank=True)
    previous_name = models.TextField(blank=True)
    renamed_at = models.DateTimeField(null=True)
    registered_at = models.DateTimeField()
    answered_at = models.DateTimeField(null=True)
    seen_at = models.DateTimeField(null=True)
    missing_since = models.DateTimeField(null=True)
    unsure_at = models.DateTimeField(null=True)
    told_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "key"], name="sync_entity_name")
        ]

    def __str__(self):
        return f"{self.kind} {self.key}"
