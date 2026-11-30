"""Django app configuration for the secrets seam (#2213 replaces it)."""

from django.apps import AppConfig


class SecretsConfig(AppConfig):
    """Holds only the plaintext stub table, in its own migration."""

    name = "parishkit.sync.secrets"
    label = "sync_secrets"
    verbose_name = "ParishKit Sync secrets (stub)"
