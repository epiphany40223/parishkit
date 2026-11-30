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
    # What an administrator calls it; editable, so outside the AAD.
    label = models.CharField(max_length=200, blank=True)
    # When its provider last accepted it; empty reads "Not checked".
    checked_at = models.DateTimeField(null=True, blank=True)
    # When it stops working unless an administrator acts (an OAuth refresh
    # token's expiry, not the access token's); empty if never.
    expires_at = models.DateTimeField(null=True, blank=True)
    # Set by the token refresh when it fails; cleared when it succeeds.
    refresh_failed_at = models.DateTimeField(null=True, blank=True)
    key_id = models.CharField(max_length=40)
    nonce = models.BinaryField()
    ciphertext = models.BinaryField()
    set_by = models.CharField(max_length=254, blank=True)
    set_at = models.DateTimeField(auto_now=True)
    # When a job last read it through its slot (``slots.value_for``), kept
    # to the minute; empty if never. Written with a queryset update, never
    # ``save()``, which would move ``set_at``.
    last_used_at = models.DateTimeField(null=True, blank=True)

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


class SlotBinding(models.Model):
    """Which stored credential fills one module's credential slot.

    ``module`` and ``slot`` are the names from the module's manifest. One
    credential can fill several slots (one Google service account for
    several modules); a bound credential cannot be deleted (``PROTECT``)
    until it is unbound.
    """

    module = models.CharField(max_length=100)
    slot = models.CharField(max_length=100)
    credential = models.ForeignKey(
        Credential, on_delete=models.PROTECT, related_name="bindings"
    )
    bound_by = models.CharField(max_length=254, blank=True)
    bound_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["module", "slot"], name="one_binding_per_slot"
            )
        ]

    def __str__(self):
        """The slot and its credential's name (never a value)."""
        return f"{self.module}.{self.slot} -> {self.credential.name}"


class EscrowConfirmation(models.Model):
    """An administrator's word that one master key is saved outside Sync.

    One row per key ID. ``fingerprint`` is the key's fingerprint when it
    was confirmed: a key file replaced under the same ID no longer matches,
    so it counts as not escrowed until it is confirmed again. Holds facts
    about the key, never the key.
    """

    key_id = models.CharField(max_length=40, unique=True)
    fingerprint = models.CharField(max_length=40)
    confirmed_by = models.CharField(max_length=254, blank=True)
    confirmed_at = models.DateTimeField()

    def __str__(self):
        """The key ID and fingerprint (never the key)."""
        return f"{self.key_id} ({self.fingerprint})"
