"""Stored credentials, encrypted (see ``parishkit.sync.secrets.crypto``)."""

from django.db import models


class Credential(models.Model):
    """One credential, encrypted with AES-256-GCM under a master key.

    ``name`` is the immutable internal slug (such as
    ``identity_provider.client_secret``) that the ciphertext is bound to:
    renaming a record would make it undecryptable, so ``save`` refuses to.
    Anything an administrator may edit lives in other columns. The value
    exists only as ``nonce`` and ``ciphertext``; ``key_id`` says which
    master key sealed it. Only ``parishkit.sync.secrets`` may import this.
    """

    name = models.CharField(max_length=100, unique=True)
    kind = models.CharField(max_length=40, default="secret")
    key_id = models.CharField(max_length=40)
    nonce = models.BinaryField()
    ciphertext = models.BinaryField()
    set_by = models.CharField(max_length=254, blank=True)
    set_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        """Name only, so a value never reaches a log or page by accident."""
        return self.name

    def save(self, *args, **kwargs):
        """Refuse to rename a stored credential (its name is in the AAD)."""
        if self.pk is not None:
            stored = Credential.objects.filter(pk=self.pk).values_list(
                "name", flat=True
            )
            if stored and stored[0] != self.name:
                raise ValueError("A stored credential's name cannot change.")
        super().save(*args, **kwargs)
