"""The one-time setup token, stored only as a hash."""

from django.db import models

SETUP = "setup"
IDENTITY = "identity"


class SetupToken(models.Model):
    """The one outstanding setup token (one row, or none).

    ``digest`` is the SHA-256 of the token; the token itself is printed
    once on the host and never stored. ``scope`` says what the wizard
    opens: every step for first-run setup, or only the identity-provider
    step when host recovery issued it after setup.

    The token is single use: the first browser to present it claims it,
    which records the SHA-256 of a fresh random value kept in that
    browser's session (``claim_digest``). From then on only that session
    reaches the wizard, and finishing the wizard deletes the row.
    """

    SCOPES = [(SETUP, "First-run setup"), (IDENTITY, "Identity provider only")]

    digest = models.CharField(max_length=64)
    scope = models.CharField(max_length=10, choices=SCOPES)
    issued_at = models.DateTimeField()
    claim_digest = models.CharField(max_length=64, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        """Always row 1: issuing a token replaces any earlier one."""
        self.pk = 1
        super().save(*args, **kwargs)
