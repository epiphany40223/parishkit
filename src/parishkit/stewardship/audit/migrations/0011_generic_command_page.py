"""Forward migration: a generic pk-admin command's page in its log entries (#2892).

Its SQL is the frozen file ``schema/migrations/0220_generic_command_page.sql``
(prefix 0220 in the repository-wide file sequence), read whole and never
parsed. It replaces ``stewardship_safe_context_v1`` (0219's body) so the
``failure`` and ``refusal`` schemas admit a ``page`` key, only with a
generic verb's ``command`` (``pages``, ``get``, ``post``, ``help``): the
Admin page's URL name, which the command key's word shape refuses for its
``_``. A failing generic ``get`` or ``post`` thus writes its durable
``admin_command_failed`` entry. It ends with a DO block that refuses to
commit unless it is installed as declared with its grants unchanged. No
model changes, so there is no state operation. Reversing needs its own
forward migration, so, like the baseline, it has no reverse operation.

It lives in the audit app, which owns the operational log, and depends on
the migration that installs the previous frozen file (0219, this app's
0010), so the files apply in prefix order. That puts it in the users swap's
closure; the swap test puts its body back after the reruns that bring back
older ones.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0220_generic_command_page.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The audit app's previous migration, which installs the previous
        # frozen file on main (0219, #2671), so the files apply in prefix
        # order.
        ("stewardship_audit", "0010_origin_check_timeout"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
