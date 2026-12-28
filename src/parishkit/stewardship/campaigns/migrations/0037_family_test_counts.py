"""Forward migration: a real Family's test email counts for go-live (#4168).

Its SQL is the frozen file ``schema/migrations/0296_family_test_counts.sql`` (prefix
0296 in the repository-wide file sequence), read whole and never parsed. It replaces
the guard of Start go-live (``stewardship_go_live_admin_v1``): the test it asks for is
an accepted sample, as before, or a delivered test made for a real Family, by the rule
the pages use (``accounts/campaign_mail.py``). It ends with a DO block that refuses to
commit unless the new function is installed with its rights, triggers and grants
unchanged. No row changes. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0296_family_test_counts.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, 0294's (#4145), so the app keeps
        # one leaf, and 0295's (#4141), so that the files apply in prefix order.
        ("stewardship_campaigns", "0036_later_reminder"),
        ("stewardship_jobs", "0061_clock_alert"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
