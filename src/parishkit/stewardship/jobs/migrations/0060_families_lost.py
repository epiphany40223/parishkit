"""Forward migration: Families lost in a ParishSoft refresh are told (#4052).

Its SQL is the frozen file ``schema/migrations/0288_families_lost.sql`` (prefix 0288
in the repository-wide file sequence), read whole and never parsed. It adds
``families_lost`` to the incident kinds, the one WARNING that is told, once, when it
opens: two shape checks admit that, and the state and notice triggers and the alerts'
words are replaced in place. It ends with a DO block that refuses to commit unless all
of it is installed with owners, grants and settings unchanged. No row changes. The
state operations record the three widened constraints. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0288_families_lost.sql"
)

# 0059_incident_ends's list plus the last one.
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
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, so the app keeps one leaf.
        ("stewardship_jobs", "0059_incident_ends"),
        # 0287 (#3214), so that the files apply in prefix order.
        ("stewardship_audit", "0018_update_run_audit"),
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
                    model_name="operationalincident", name="ops_incident_shape"
                ),
                migrations.AddConstraint(
                    model_name="operationalincident",
                    constraint=models.CheckConstraint(
                        condition=models.Q(occurrences__gte=1)
                        & models.Q(last_seen__gte=models.F("first_seen"))
                        & (
                            models.Q(resolved_at__isnull=True)
                            | models.Q(resolved_at__gte=models.F("last_seen"))
                        )
                        & (
                            models.Q(level="WARNING", last_notice_at__isnull=True)
                            & ~models.Q(kind="families_lost")
                            | models.Q(
                                level="WARNING",
                                kind="families_lost",
                                last_notice_at__gte=models.F("first_seen"),
                            )
                            & models.Q(last_notice_at__isnull=False)
                            | models.Q(
                                level="CRITICAL",
                                last_notice_at__gte=models.F("first_seen"),
                            )
                            & models.Q(last_notice_at__isnull=False)
                        ),
                        name="ops_incident_shape",
                    ),
                ),
                migrations.RemoveConstraint(
                    model_name="operationalnotice", name="ops_notice_shape"
                ),
                migrations.AddConstraint(
                    model_name="operationalnotice",
                    constraint=models.CheckConstraint(
                        condition=models.Q(level__in=("WARNING", "CRITICAL"))
                        & models.Q(incident_version__gte=1)
                        & models.Q(occurrences__gte=1)
                        & models.Q(observed_at__gte=models.F("first_seen")),
                        name="ops_notice_shape",
                    ),
                ),
            ],
        ),
    ]
