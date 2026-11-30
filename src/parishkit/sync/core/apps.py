"""Django app configuration for the Sync core."""

from django.apps import AppConfig


class CoreConfig(AppConfig):
    """The Sync core app; its label keeps its tables apart from other apps'."""

    name = "parishkit.sync.core"
    label = "sync_core"
    verbose_name = "ParishKit Sync core"

    def ready(self):
        """Register the core's system checks."""
        from . import checks  # noqa: F401
