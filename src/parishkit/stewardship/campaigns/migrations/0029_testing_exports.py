"""Forward migration: exports of Testing answers, deleted at go-live.

#3151 slice 4. Its SQL is the frozen file
``schema/migrations/0237_testing_exports.sql`` (prefix 0237 in the
repository-wide file sequence), read whole and never parsed. An export made
from a Testing rehearsal's answers carries that rehearsal in its parameters,
and joins the go-live cleanup with its attempts, receipts and capture. It
ends with a DO block that refuses to commit unless it is installed as
declared. The state operation records the widened category check, so
``makemigrations --check`` stays clean. Reversing needs its own forward
migration.

It lives in the campaigns app, which owns the cleanup inventory and its
category check, and depends on the migration that installs the previous
frozen file, so the files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0237_testing_exports.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The migration that installs the previous frozen file (0236).
        ("stewardship_campaigns", "0028_testing_report_emails"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="productioncleanuptarget",
                    name="production_target_category",
                ),
                migrations.AddConstraint(
                    model_name="productioncleanuptarget",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            (
                                "category__in",
                                [
                                    "baselines",
                                    "session_data",
                                    "family_sessions",
                                    "ministry_requests",
                                    "occurrences",
                                    "occurrence_events",
                                    "outbox_events",
                                    "outbox_messages",
                                    "outbox_renders",
                                    "proposals",
                                    "rehearsal_credentials",
                                    "rehearsal_macs",
                                    "schedule_fulfillments",
                                    "source_pins",
                                    "submission_receipts",
                                    "submissions",
                                    "prior_inventory_targets",
                                    "daily_digest_recipients",
                                    "daily_digest_ready",
                                    "daily_digest_snapshots",
                                    "daily_digest_fact_pins",
                                    "recovery_replacements",
                                    "weekly_digest_recipients",
                                    "weekly_digest_snapshots",
                                    "engagement",
                                    "report_email_recipients",
                                    "report_email_snapshots",
                                    "report_email_fact_pins",
                                    "proposal_reviews",
                                    "proposal_resolutions",
                                    "added_member_links",
                                    "refresh_checks",
                                    "census_additions",
                                    "census_addition_resolutions",
                                    "ministry_revisions",
                                    "ministry_roster_entries",
                                    "pledge_reviews",
                                    "pledge_refresh_checks",
                                    "pledge_open_checks",
                                    "limitation_reviews",
                                    "information_items",
                                    "information_revisions",
                                    "publication_plans",
                                    "publication_entities",
                                    "publication_fields",
                                    "review_runs",
                                    "report_email_tests",
                                    "report_exports",
                                ],
                            )
                        ),
                        name="production_target_category",
                    ),
                ),
            ],
        ),
    ]
