"""Forward migration: the schema half of the openssl backup key (#2548).

Its SQL is the frozen file ``schema/migrations/0213_backup_key_openssl.sql``
(prefix 0213), read whole and never parsed. It widens
the operational log's closed event list (``operational_event_safe``) with
``backup_key_unusable``, and lets the backup worker's login record that one
CRITICAL entry (the log writer trigger). It is also the upgrade's rollback
guard: once it has committed, the previous release's upgrade check no
longer answers ``t``, so that release's image-only rollback refuses
(operations specification, "Sealed backup files", Schema). The file ends
with a DO block that refuses to commit unless all of it is installed as
declared. Neither the check nor the function are in Django's model state,
so no state operation is needed. Reversing needs its own forward
migration.

It lives in the audit app, which owns the operational log, and depends on
the migration that installs the previous frozen file, so the files apply in
prefix order. That puts it in the users swap's closure; the swap test puts
its body and its check back after the reruns that bring back older ones.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0213_backup_key_openssl.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The audit app's previous migration (0187, #2228).
        ("stewardship_audit", "0008_consumer_readmission_log"),
        # The migration that installs the previous frozen file on main
        # (0212, #2574), so the files apply in prefix order.
        ("stewardship_campaigns", "0023_draft_links"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
