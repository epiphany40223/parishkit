"""Forward migration: the live-only report functions go (#3903).

Its SQL is the frozen file ``schema/migrations/0276_one_report_function.sql``
(prefix 0276, assigned in the repository-wide file sequence), read whole and
never parsed. The captures of the Financial, Additional information and Ministry
exports, and the leader emails' facts, read live answers through the functions that
take the answers to read, as the pages do. The fourteen functions nothing calls any
more are dropped. It ends with a DO block that refuses to commit unless all of that
holds and the replaced functions kept their owner, grants and settings. No model
changes, so there is no state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0276_one_report_function.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0069_ministry_contacts_speed"),
        # The migration that installs the previous frozen file, so the files apply
        # in prefix order.
        ("stewardship_jobs", "0058_bulk_alert_words"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
