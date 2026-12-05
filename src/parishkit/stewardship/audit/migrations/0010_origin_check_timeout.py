"""Forward migration: the origin check's durable timeout record (#2671 H2).

Its SQL is the frozen file ``schema/migrations/0219_origin_check_timeout.sql``
(prefix 0219 in the repository-wide file sequence; renumbered at train time
if the sequence moved), read whole and never parsed. It replaces
``stewardship_safe_context_v1`` (0206's body) so the timeout context admits
``origin_check`` as what was stopped and ``origin_check_worker`` as the
helper: the go-live public web address check's DNS helper, killed at its
five-second limit. It ends with a DO block that refuses to commit unless it
is installed as declared with its grants unchanged. No model changes, so
there is no state operation. Reversing needs its own forward migration, so,
like the baseline, it has no reverse operation.

It lives in the audit app, which owns the operational log, and depends on
the migration that installs the previous frozen file, so the files apply in
prefix order. That puts it in the users swap's closure; the swap test puts
its body back after the reruns that bring back older ones.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0219_origin_check_timeout.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The audit app's previous migration (0213, #2548).
        ("stewardship_audit", "0009_backup_key_openssl"),
        # The migration that installs the previous frozen file on main
        # (0216, #2553), so the files apply in prefix order.
        ("stewardship_campaigns", "0025_carry_send_stop"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
