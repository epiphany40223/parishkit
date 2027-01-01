"""Django app configuration for the job runner."""

from django.apps import AppConfig


class JobsConfig(AppConfig):
    """Runs, their steps, and each job's schedule (#2214)."""

    name = "parishkit.sync.jobs"
    label = "sync_jobs"
    verbose_name = "ParishKit Sync jobs"
