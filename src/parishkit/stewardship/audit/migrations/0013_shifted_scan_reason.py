"""Forward migration: a shifted ParishSoft read names its check (#2911).

Its SQL is the frozen file ``schema/migrations/0222_shifted_scan_reason.sql``
(prefix 0222 in the repository-wide file sequence), read whole and never
parsed. It replaces ``stewardship_safe_context_v1`` (0221's body) so the
``failure`` schema admits ``shift`` and ``collection``, each a closed word
list and only with ``shifted_scan``: which consistency check found
ParishSoft's data changing mid-read, and the collection it was reading
(``parishsoft_pagination.SHIFT_CHECKS``, ``SOURCE_COLLECTIONS``); and
``record_kind`` with ``record``, only with the ``dangling_reference`` check
and always together: the record a dangling reference names, a closed kind
(``source.canonical.RECORD_KINDS``) and its positive ParishSoft ID, never a
name, so an operator can correct it in ParishSoft. The worker
may already append failure entries, so no grant changes. It ends with a DO
block that refuses to commit unless it is installed as declared with its
grants unchanged. No model changes, so there is no state operation.
Reversing needs its own forward migration, so, like the baseline, it has no
reverse operation.

It lives in the audit app, which owns the operational log, and depends on
the migration that installs the previous frozen file (0221, this app's
0012), so the files apply in prefix order. That puts it in the users swap's
closure; the swap test puts its body back after the reruns that bring back
older ones.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0222_shifted_scan_reason.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The audit app's previous migration, which installs the previous
        # frozen file (0221, #2889), so the files apply in prefix order.
        ("stewardship_audit", "0012_backup_dump_timeout"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
