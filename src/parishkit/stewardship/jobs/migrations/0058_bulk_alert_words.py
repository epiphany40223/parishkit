"""Forward migration: the failed-send alert names trying many again at once (#3938).

Its SQL is the frozen file ``schema/migrations/0275_bulk_alert_words.sql``
(prefix 0275 in the repository-wide file sequence), read whole and never
parsed. It creates nothing and changes no table: it replaces the operational
alert content function ``stewardship_ops_content_v2`` in place, copied whole
from 0266, with one more sentence in the words of ``send_emails_failed``, as
``jobs/operational_content.py`` now renders them. It ends with a DO block that
refuses to commit unless exactly that body is installed with the function's
owner, grants and settings unchanged. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0275_bulk_alert_words.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, so the app keeps one leaf.
        ("stewardship_jobs", "0057_follow_up_halt_log"),
        # The migration that installs the previous frozen file (0274, #1063),
        # so the files apply in prefix order.
        ("stewardship_campaigns", "0032_own_family_pages"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
