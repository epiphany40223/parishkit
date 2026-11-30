"""Django app configuration for Sync's first-run setup."""

from django.apps import AppConfig


class SetupConfig(AppConfig):
    """The setup wizard, its token, and the host-side commands."""

    name = "parishkit.sync.setup"
    label = "sync_setup"
    verbose_name = "ParishKit Sync setup"
