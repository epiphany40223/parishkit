"""Forward migration: two alerts about the server's updater (#3553).

Its SQL is the frozen file ``schema/migrations/0260_update_alerts.sql``
(prefix 0260 in the repository-wide file sequence), read whole and never
parsed. It adds ``update_failed`` and ``update_checks_stopped`` to the
incident kinds, gives their alerts the titles and words that
``jobs/operational_content.py`` renders, and admits the failure word of the
collector's check that reads the updater's report. It ends with a DO block
that refuses to commit unless all of it is installed with owners, grants and
settings unchanged.
The state operations record the widened ``ops_incident_kind`` constraint
(generated from ``IncidentKind``). Reversing needs its own forward
migration, so it has no reverse operation.
"""

from pathlib import Path

from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0260_update_alerts.sql"
)

# 0050_family_submit_failure's list plus the last two.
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
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration (frozen 0255), so the app keeps
        # one leaf.
        ("stewardship_jobs", "0051_signin_alert_titles"),
        # The migration that installs the previous frozen file (0258, #3495),
        # so the files apply in prefix order.
        ("stewardship_responses", "0048_keep_limitation_decision"),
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
