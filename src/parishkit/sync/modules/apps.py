"""Django app configuration for the module framework."""

from django.apps import AppConfig


class ModulesConfig(AppConfig):
    """Module config, its revisions and each module's state store (#2216)."""

    name = "parishkit.sync.modules"
    label = "sync_modules"
    verbose_name = "ParishKit Sync modules"

    def ready(self):
        """Register the manifest check."""
        from . import checks  # noqa: F401
