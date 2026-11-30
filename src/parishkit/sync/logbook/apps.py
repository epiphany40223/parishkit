"""Django app configuration for Sync's log table."""

from django.apps import AppConfig


class LogsConfig(AppConfig):
    """The log records that ``SyncLogHandler`` writes (logging spec, Log)."""

    name = "parishkit.sync.logbook"
    label = "sync_logs"
    verbose_name = "ParishKit Sync logs"
