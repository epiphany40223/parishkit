"""Forward migration: Load again for a failed final setup load (#2506).

Its SQL is the frozen file ``schema/migrations/0205_setup_final_load_again.sql``
(prefix 0205 in the repository-wide file sequence; renumbered at train time
if the sequence moved), read whole and never parsed. It creates
``stewardship_setup_final_retry_v1``, the predicate that admits a
web-created final setup load only as Load again's retry, lets the web login
create ``setup_finalize`` in the task-type creator map, and makes the task
login guard ask the predicate for every such row. It ends with a DO block
that refuses to commit unless all of it is installed as declared. No model
state changes. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0205_setup_final_load_again.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The accounts app's previous migration, which installs 0204 (the
        # frozen file just before this one's 0205).
        ("stewardship_accounts", "0043_grant_match"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
