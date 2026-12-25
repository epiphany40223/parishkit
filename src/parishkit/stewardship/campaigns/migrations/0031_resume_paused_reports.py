"""Forward migration: resuming mail leaves out paused reports (#3783).

Its SQL is the frozen file ``schema/migrations/0267_resume_paused_reports.sql``
(prefix 0267 in the repository-wide file sequence), read whole and never
parsed. It replaces the view of the report emails that a resume of campaign
mail sends, without those of a report that is itself paused, so that neither
the preview's counts nor the occurrences that confirming creates include them.
It ends with a DO block that refuses to commit unless the view is installed as
declared, with owner, grants and options unchanged. No model changes, so there
is no state operation. Reversing needs its own forward migration, so it has no
reverse operation.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0267_resume_paused_reports.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, so the app keeps one leaf.
        ("stewardship_campaigns", "0030_commitment_overlap"),
        # The migration that installs the previous frozen file (0266, #3724),
        # so the files apply in prefix order.
        ("stewardship_jobs", "0056_send_alerts"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
