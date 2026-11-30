"""The administrator allowlist and the configured identity provider."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .identity import normalize_address
from .providers import ENTRA, KINDS

DEVICE = "device"
APPEARANCES = [(DEVICE, "Device"), ("light", "Light"), ("dark", "Dark")]


class IdentityProvider(models.Model):
    """The one identity provider administrators sign in with (one row).

    The OAuth client secret is not here: it goes through
    ``parishkit.sync.secrets`` under ``CLIENT_SECRET``.
    """

    CLIENT_SECRET = "identity_provider.client_secret"

    kind = models.CharField(max_length=20, choices=[(k, k) for k in KINDS])
    client_id = models.CharField(max_length=255)
    # Microsoft Entra only: the parish's own tenant (a GUID).
    tenant_id = models.CharField(max_length=36, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def current(cls) -> "IdentityProvider | None":
        """Return the configured provider, or ``None`` before setup."""
        return cls.objects.filter(pk=1).first()

    def save(self, *args, **kwargs):
        """Always row 1: there is exactly one identity provider."""
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def configure(cls, kind: str, client_id: str, tenant_id: str = "") -> bool:
        """Save the provider; return whether existing bindings were reset.

        Bindings record the issuer and subject. Another kind or tenant
        changes the issuer, and another client ID can change the subject
        (Microsoft Entra issues a different ``sub`` per application), so
        every bound administrator would be refused as an account change.
        Their bindings are reset instead, ending their sessions; each binds
        again at the next sign-in. Changing only the client secret keeps
        them.
        """
        tenant_id = tenant_id if kind == ENTRA else ""
        with transaction.atomic():
            old = cls.current()
            cls(kind=kind, client_id=client_id, tenant_id=tenant_id).save()
            changed = old is not None and (old.kind, old.client_id, old.tenant_id) != (
                kind,
                client_id,
                tenant_id,
            )
            if changed:
                for entry in AllowlistEntry.objects.exclude(subject=""):
                    entry.reset_binding()
        return changed


class AllowlistEntry(models.Model):
    """One administrator address, and the identity bound to it.

    ``issuer`` and ``subject`` are empty until the address first signs in,
    then authoritative: the same address with another subject is refused.
    ``user`` is the Django user whose sessions this entry backs; removing
    the entry or resetting its binding deletes that user, which ends every
    session it had.
    """

    address = models.EmailField(max_length=254, unique=True)
    issuer = models.CharField(max_length=255, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    bound_at = models.DateTimeField(null=True, blank=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="allowlist_entry",
    )
    added_at = models.DateTimeField(auto_now_add=True)
    added_by = models.CharField(max_length=254, blank=True)
    # Light or dark pages for this administrator, on every browser they use;
    # "device" follows the browser's own setting (#2436).
    appearance = models.CharField(max_length=10, choices=APPEARANCES, default=DEVICE)

    class Meta:
        ordering = ["address"]
        verbose_name_plural = "allowlist entries"

    def __str__(self):
        """The address."""
        return self.address

    @property
    def bound(self) -> bool:
        """Say whether a first sign-in has recorded the identity."""
        return bool(self.issuer and self.subject)

    def save(self, *args, **kwargs):
        """Store the address normalized, as sign-in compares it.

        Every writer (setup, Settings, the host recovery command) goes
        through here, so a mixed-case address can neither miss its sign-in
        nor exist twice in different cases.
        """
        address = normalize_address(self.address)
        if address is None:
            raise ValueError("An allowlist entry needs a valid email address.")
        self.address = address
        super().save(*args, **kwargs)

    def reset_binding(self) -> None:
        """Forget the bound identity and end the entry's sessions.

        One transaction (SQLite's write lock), so a sign-in cannot run
        between clearing the binding and deleting the old user.
        """
        with transaction.atomic():
            user = self.user
            self.issuer = self.subject = ""
            self.bound_at = None
            self.user = None
            self.save()
            if user is not None:
                user.delete()


@receiver(post_delete, sender=AllowlistEntry)
def _end_sessions(sender, instance, **kwargs):
    """Removing an entry deletes its user, so its sessions stop working."""
    if instance.user_id is not None:
        get_user_model().objects.filter(pk=instance.user_id).delete()
