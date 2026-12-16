"""Forward migration: the Family form's email opt-out from ParishSoft (#3273).

Its SQL is the frozen file ``schema/migrations/0243_email_opt_out_prefill.sql``
(prefix 0243 in the repository-wide file sequence), read whole and never
parsed. It replaces the one function that reads a household field from
ParishSoft, so the opt-out is the Family's ``sendNoMail`` flag. It ends with
a DO block that refuses to commit unless that is installed as declared.
No model changes, so there is no state operation. Reversing needs its own
forward migration, so, like the baseline, it has no reverse operation.

It depends on the migration that installs the previous frozen file (0242,
#3257), which is also the app's previous one, so the files apply in prefix
order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0243_email_opt_out_prefill.sql"
)


class Migration(migrations.Migration):
    dependencies = [("stewardship_responses", "0037_home_address_prefill")]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
