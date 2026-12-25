"""Forward migration: the alerts about mail that waits for a person (#3724, #3734).

Its SQL is the frozen file ``schema/migrations/0266_send_alerts.sql`` (prefix
0266 in the repository-wide file sequence), read whole and never parsed. It
adds ``mail_preparation_failed`` and ``send_emails_failed`` to the incident kinds and
gives their alerts the titles and words that ``jobs/operational_content.py``
renders. It ends with a DO block that refuses to commit unless all of it is
installed with owner, grants and settings unchanged. The state operations
record the widened ``ops_incident_kind`` constraint (generated from
``IncidentKind``). Reversing needs its own forward migration, so it has no
reverse operation.
"""

from pathlib import Path

from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0266_send_alerts.sql"
)

# 0055_disk_alert's list plus the last two.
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
    "mail_preparation_failed",
    "send_emails_failed",
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, which also installs the previous
        # frozen file (0265, #3768), so the files apply in prefix order.
        ("stewardship_jobs", "0055_disk_alert"),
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
