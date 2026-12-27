"""Forward migration: incidents without a recovery end, and two get a kind (#3766).

Its SQL is the frozen file ``schema/migrations/0283_incident_ends.sql`` (prefix
0283 in the repository-wide file sequence), read whole and never parsed. It adds
``backup_key_unusable`` and ``retry_refusal_unrecorded`` to the incident kinds and
``remind`` to the actions, and replaces four functions in place: the state and
notice triggers, which tell a failure that fell in the pause between repeats once
the pause is over and end a quiet incident without a notice; the check of which
kind a log entry opens; and the alerts' words. It ends with a DO block that refuses
to commit unless all of it is installed with owners, grants and settings unchanged.
No row changes. The state operations record the two widened constraints. Reversing
needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0283_incident_ends.sql"
)

# 0056_send_alerts's list plus the last two.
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
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, so the app keeps one leaf.
        ("stewardship_jobs", "0058_bulk_alert_words"),
        # The migration that installs the previous frozen file (0282, #3714),
        # so the files apply in prefix order.
        ("stewardship_responses", "0055_new_member_request_checks"),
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
                migrations.RemoveConstraint(
                    model_name="operationalincident", name="ops_incident_action"
                ),
                migrations.AddConstraint(
                    model_name="operationalincident",
                    constraint=models.CheckConstraint(
                        condition=models.Q(action__in=("observe", "remind", "resolve")),
                        name="ops_incident_action",
                    ),
                ),
            ],
        ),
    ]
