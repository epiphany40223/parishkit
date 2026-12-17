"""Forward migration: an ignored New Member's Ministry requests are set aside (#3307).

Its SQL is the frozen file
``schema/migrations/0251_ignored_member_requests.sql`` (prefix 0251 in the
repository-wide file sequence), read whole and never parsed. One new function
says which requests are set aside; the two guards of a follow-up decision refuse
them, and the Ministry lists leave them out. It ends with a DO block that refuses
to commit unless all are installed as declared. No model changes, so there is no
state operation. Reversing needs its own forward migration, so, like the
baseline, it has no reverse operation.

It depends on the migration that installs the previous frozen file, so the
files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0251_ignored_member_requests.sql"
)


class Migration(migrations.Migration):
    dependencies = [("stewardship_responses", "0043_ministry_submit_rule")]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
