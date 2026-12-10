"""Forward migration: the timeout log admits ``backup_dump`` (#2889).

Its SQL is the frozen file ``schema/migrations/0221_backup_dump_timeout.sql``
(prefix 0221 in the repository-wide file sequence), read whole and never
parsed. It replaces ``stewardship_safe_context_v1`` (0220's body) so the
``timeout`` schema's ``what`` admits ``backup_dump``: the backup's pg_dump
stopped at its limit (``backup.DUMP_SECONDS``, #2671 H6). The backup login
may already append timeout entries, so no grant changes. It ends with a DO
block that refuses to commit unless it is installed as declared with its
grants unchanged. No model changes, so there is no state operation.
Reversing needs its own forward migration, so, like the baseline, it has no
reverse operation.

It lives in the audit app, which owns the operational log, and depends on
the migration that installs the previous frozen file (0220, this app's
0011), so the files apply in prefix order. That puts it in the users swap's
closure; the swap test puts its body back after the reruns that bring back
older ones.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0221_backup_dump_timeout.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The audit app's previous migration, which installs the previous
        # frozen file (0220, #2892), so the files apply in prefix order.
        ("stewardship_audit", "0011_generic_command_page"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
