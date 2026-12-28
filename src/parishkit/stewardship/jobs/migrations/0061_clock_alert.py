"""Forward migration: a server clock that was set back is told (#4141).

Its SQL is the frozen file ``schema/migrations/0295_clock_alert.sql`` (prefix 0295
in the repository-wide file sequence), read whole and never parsed. It adds
``clock_set_back`` to the incident kinds and its words to the alerts' words, whose
function is replaced in place. It ends with a DO block that refuses to commit unless
both are installed with owner, grants and settings unchanged. No row changes. The
state operations record the widened constraint. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0295_clock_alert.sql"
)

# 0060_families_lost's list plus the last one.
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
    "backup_key_unusable",
    "retry_refusal_unrecorded",
    "families_lost",
    "clock_set_back",
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, so the app keeps one leaf.
        ("stewardship_jobs", "0060_families_lost"),
        # 0294 (#4145), so that the files apply in prefix order.
        ("stewardship_campaigns", "0036_later_reminder"),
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
