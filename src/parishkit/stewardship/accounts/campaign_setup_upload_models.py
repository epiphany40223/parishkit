"""The uploaded starting file of a new site's first campaign (#527).

One row at most. It keeps the file as it was uploaded, not what the reader found
in it: each page reads the bytes again, so today's rules and this site's own files
always count, and nothing half checked can be used later. The table's guard
(migration 0281) says who may write it, and when; ``campaign_setup_upload`` is the
one module that does.
"""

from django.db import models
from django.db.models.functions import Now

from parishkit.stewardship.storage import UTCDateTimeField

# The one row's key, and the most characters of a file's name.
ONLY, NAME_LIMIT = 1, 200


class CampaignSetupUpload(models.Model):
    """The file that waits for Create the campaign. The guard sets its version, which
    grows with each replacement, and its time."""

    id = models.SmallIntegerField(primary_key=True, default=ONLY, editable=False)
    version = models.BigIntegerField(default=1)
    name = models.CharField(max_length=NAME_LIMIT)
    sha256 = models.CharField(max_length=64)
    data = models.BinaryField()
    uploaded_by = models.UUIDField()
    uploaded_at = UTCDateTimeField(db_default=Now())

    class Meta:
        db_table = "stewardship_campaign_setup_file"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id=1), name="campaign_setup_file_one"
            ),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"^[^[:cntrl:]/]+$"),
                name="campaign_setup_file_name",
            ),
            models.CheckConstraint(
                condition=models.Q(sha256__regex=r"^[0-9a-f]{64}$"),
                name="campaign_setup_file_sha256",
            ),
        ]
