"""Forward migration: the alert about the server's disk (#3768).

Its SQL is the frozen file ``schema/migrations/0265_disk_alert.sql`` (prefix
0265 in the repository-wide file sequence), read whole and never parsed. It
adds ``disk_low`` to the incident kinds, gives its alert the title and words
that ``jobs/operational_content.py`` renders, and admits the failure word of
the collector's check of the disk. It ends with a DO block that refuses to
commit unless all of it is installed with owners, grants and settings
unchanged. The state operations record the widened ``ops_incident_kind``
constraint (generated from ``IncidentKind``). Reversing needs its own forward
migration, so it has no reverse operation.
"""

from pathlib import Path

from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0265_disk_alert.sql"
)

# 0052_update_alerts's list plus the last one.
KINDS = (
    "database_unavailable",
    "storage_integrity",
    "task_failed",
    "system_failure",
    "source_refresh_failed",
    "source_stale",
    "source_tenant_mismatch",
    "source_destructive_change",
    "mail_provider_unavailable",
    "scheduler_lag",
    "worker_unavailable",
    "admin_abuse",
    "family_abuse",
    "limiter_unavailable",
    "limiter_state_lost",
    "publication_ambiguous",
    "production_cleanup_failed",
    "backup_rpo_breach",
    "backup_offsite_failed",
    "backup_key_changed",
    "source_retention_failing",
    "purge_inconsistency",
    "purge_cleanup_failed",
    "automation_approved",
    "automation_irreversible",
    "automation_policy_change",
    "automation_refused",
    "web_unhealthy",
    "family_submit_failed",
    "update_failed",
    "update_checks_stopped",
    "disk_low",
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, which also installs the previous
        # frozen file (0264, #3791), so the files apply in prefix order.
        ("stewardship_jobs", "0054_mail_alert_words"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="operationalincident", name="ops_incident_kind"
                ),
                migrations.AddConstraint(
                    model_name="operationalincident",
                    constraint=models.CheckConstraint(
                        condition=models.Q(kind__in=KINDS), name="ops_incident_kind"
                    ),
                ),
            ],
        ),
    ]
