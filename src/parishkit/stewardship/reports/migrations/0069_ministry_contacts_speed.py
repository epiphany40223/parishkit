"""Forward migration: Ministry contacts look their rows up by key (#3947).

Its SQL is the frozen file ``schema/migrations/0273_ministry_contacts_speed.sql``
(prefix 0273, assigned in the repository-wide file sequence), read whole and
never parsed. It replaces ``stewardship_ministry_packet_v1`` and ``_v2`` (the
contact details of Ministry requests) and ``stewardship_ministry_report_v5`` (By
Ministry, for the answers it is given), so that each does its work once rather
than once per request or per Ministry. Every result stays the same. It ends with a
DO block that refuses to commit unless exactly those bodies are installed with each
function's owner, grants and settings unchanged. No model changes, so there is no
state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0273_ministry_contacts_speed.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0068_drop_exact_exports"),
        # The migration that installs the previous frozen file, so the files apply
        # in prefix order.
        ("stewardship_audit", "0016_split_audit_check"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
