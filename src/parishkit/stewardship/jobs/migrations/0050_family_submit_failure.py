"""Forward migration: a Family's failed submit opens an incident (#3317).

Its SQL is the frozen file
``schema/migrations/0248_family_submit_failure.sql`` (prefix 0248 in the
repository-wide file sequence), read whole and never parsed. It adds
``family_submit_failed`` to the operational event list and the incident
kinds, gives its entry a closed context schema, lets the web login write
that one CRITICAL entry, maps it to its incident, and gives the alert its
title and instructions. It also creates the granted definer
``stewardship_current_submit_failures_v1(integer)``, which says which
failures are current (runtime_grants.CLOSURE_FUNCTIONS). It ends with a DO
block that refuses to commit unless all of it is installed with owners,
grants and settings unchanged.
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
    / "0248_family_submit_failure.sql"
)

# 0012_web_health's list plus family_submit_failed.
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
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_jobs", "0049_alert_repeat_backoff"),
        # The migration that installs the previous frozen file on main
        # (0247, #3319), so the files apply in prefix order.
        ("stewardship_responses", "0041_card_answers"),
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
