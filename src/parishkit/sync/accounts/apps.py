"""Django app configuration for Sync sign-in."""

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """Allowlist, identity provider and sign-in."""

    name = "parishkit.sync.accounts"
    label = "sync_accounts"
    verbose_name = "ParishKit Sync sign-in"

    def ready(self):
        """Connect the signal that ends a removed entry's sessions."""
        from . import models  # noqa: F401
