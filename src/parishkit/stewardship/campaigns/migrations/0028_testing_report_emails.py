"""Forward migration: report and Ministry leader emails count Testing answers.

#3151 slice 4. Its SQL is the frozen file
``schema/migrations/0236_testing_report_emails.sql`` (prefix 0236 in the
repository-wide file sequence), read whole and never parsed. In Testing mode
a report email's send records, lists and counts its rehearsal's answers, and
a Ministry leader email's counts are of its requests; a report email test
made in Testing joins the go-live cleanup. It ends with a DO block that
refuses to commit unless it is installed as declared. The state operation
records the widened category check, so ``makemigrations --check`` stays
clean. Reversing needs its own forward migration.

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
    / "0236_testing_report_emails.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0064_testing_pledge_reads"),
        ("stewardship_campaigns", "0027_testing_review_cleanup"),
        # The migration that installs the previous frozen file (0235, #3151).
        ("stewardship_responses", "0034_testing_review_actions"),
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
                                ],
                            )
                        ),
                        name="production_target_category",
                    ),
                ),
            ],
        ),
    ]
