"""Which failed updates the server itself told Administrators about (#3590).

When an update leaves the site down, its updater tells them with the one-off
``pk-stewardship update-notice`` (``update_notice``), because the portal's own
alert (``jobs.update_health``) waits for a site that runs. One row is one run
of the updater, by its run ID, so a run is told once however often the command
is started, and the portal leaves a run that was told alone.

The row is no queue entry: nothing reads it to send anything, so a command
that was killed leaves nothing to send again. It holds no address, text,
release or credential. The guard in
``schema/migrations/0261_update_notice.sql`` is the boundary.
"""

from datetime import timedelta

from django.db import models
from django.db.models.functions import Now

from parishkit.stewardship.storage import UTCDateTimeField

from .update_facts import OUTCOMES, STATES

# A row still "sending" after this long has lost its command: longer than the
# command may take (update_notice.LIMIT_SECONDS and SETTLE_SECONDS).
LEASE = timedelta(minutes=5)
# A run whose message may have arrived, with none accepted, may be told again
# only so long after its last try ended, and so long after its first began.
# The guard holds both too.
AGAIN_AFTER = timedelta(hours=1)
AGAIN_WITHIN = timedelta(hours=24)


class UpdateNotice(models.Model):
    """One run's notice. The guard sets both times from the database's clock."""

    id = models.CharField(max_length=16, primary_key=True)
    outcome = models.CharField(max_length=16)
    created_at = UTCDateTimeField(db_default=Now())
    state = models.CharField(max_length=16)
    state_at = UTCDateTimeField(db_default=Now())

    class Meta:
        db_table = "stewardship_update_notice"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id__regex=r"^[0-9a-f]{16}$"),
                name="update_notice_run",
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__in=tuple(OUTCOMES)),
                name="update_notice_outcome",
            ),
            models.CheckConstraint(
                condition=models.Q(state__in=STATES), name="update_notice_state"
            ),
        ]
