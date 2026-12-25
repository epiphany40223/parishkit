"""Forward migration: the mail alert leads to System health (#3791).

Its SQL is the frozen file ``schema/migrations/0264_mail_alert_words.sql``
(prefix 0264 in the repository-wide file sequence), read whole and never
parsed. It creates nothing and changes no table: it replaces the operational
alert content function ``stewardship_ops_content_v2`` in place, copied whole
from 0260, with the words of ``mail_provider_unavailable`` as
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
    / "0264_mail_alert_words.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, so the app keeps one leaf.
        ("stewardship_jobs", "0053_update_notice"),
        # The migration that installs the previous frozen file (0263, #3720),
        # so the files apply in prefix order.
        ("stewardship_accounts", "0049_recover_designated_staff"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
