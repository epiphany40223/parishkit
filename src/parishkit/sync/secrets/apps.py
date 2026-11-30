"""Django app configuration for the encrypted credential store."""

from django.apps import AppConfig


class SecretsConfig(AppConfig):
    """The encrypted credential store (see the package docs)."""

    name = "parishkit.sync.secrets"
    label = "sync_secrets"
    verbose_name = "ParishKit Sync credentials"
