"""The plaintext secret stub. #2213 replaces this; it never ships."""

from django.db import models


class PlaintextSecretStub(models.Model):
    """A secret stored in PLAINTEXT until #2213's encrypted store exists.

    #2213 replaces this and drops the table; never ships. Only
    ``parishkit.sync.secrets`` may import it.
    """

    name = models.CharField(max_length=100, unique=True)
    value = models.TextField()

    def __str__(self):
        """Name only, so the value never reaches a log or page by accident."""
        return self.name
