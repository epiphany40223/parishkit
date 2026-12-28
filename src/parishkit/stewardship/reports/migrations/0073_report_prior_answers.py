"""Forward migration: a report email recorded as not sent counts as not sent (#4128).

Its SQL is the frozen file ``schema/migrations/0293_report_prior_answers.sql`` (prefix
0293 in the repository-wide file sequence), read whole and never parsed. It replaces
``stewardship_report_email_prior_v1``, which tells a report send whether an address
already has, or may already have, what it sends: an earlier email whose unknown outcome
an Administrator settled as not sent no longer makes the send wait. The file ends with a
DO block that refuses to commit unless the function is installed as written, with its
owner, grants and settings unchanged. No row changes. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0293_report_prior_answers.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The reports app's previous migration, so the app keeps one leaf.
        ("stewardship_reports", "0072_family_search_words"),
        # The previous frozen file (0290), so the files apply in prefix order.
        ("stewardship_campaigns", "0035_boundary_retry"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
