"""Forward migration: a resume skips a reminder that a later one overtook (#4145).

Its SQL is the frozen file ``schema/migrations/0294_later_reminder.sql`` (prefix 0294 in
the repository-wide file sequence), read whole and never parsed. It replaces the
paused-delivery resume plan (``stewardship_delivery_family_recovery``): for a Family
that a later reminder reached, or may have, it makes nothing of an earlier one and skips
an existing occurrence as ``later_reminder``, as Family planning does. The file ends
with a DO block that refuses to commit unless the new view is installed with its summary
and grants unchanged. No row changes. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0294_later_reminder.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, 0290's (#4074), and 0293's (#4128),
        # so the app keeps one leaf and the files apply in prefix order.
        ("stewardship_campaigns", "0035_boundary_retry"),
        ("stewardship_reports", "0073_report_prior_answers"),
        # The newest earlier text of the view: 0211's (#2563).
        ("stewardship_jobs", "0046_resend_after_reminder"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
