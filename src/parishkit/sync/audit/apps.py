"""Django app configuration for the audit seam."""

from django.apps import AppConfig


class AuditConfig(AppConfig):
    """The minimal audit table that #2215 replaces."""

    name = "parishkit.sync.audit"
    label = "sync_audit"
    verbose_name = "ParishKit Sync audit"
