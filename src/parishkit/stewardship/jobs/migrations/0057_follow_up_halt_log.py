"""Forward migration: the log entry for a halt that a follow-up met (#3868).

Its SQL is the frozen file ``schema/migrations/0270_follow_up_halt_log.sql``
(prefix 0270 in the repository-wide file sequence), read whole and never
parsed. It creates one ``SECURITY DEFINER`` trigger function and its trigger on
``stewardship_outbox_address_retry``, which write the ``mail_provider_failed``
entry when a follow-up ends with the reason ``family_mail_halted``. It replaces
nothing, grants nothing and touches no row, and ends with a DO block that
refuses to commit unless both are installed as declared. The model state does
not change. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0270_follow_up_halt_log.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_jobs", "0056_send_alerts"),
        # The migration that installs the previous frozen file (0269, #3012), so
        # the files apply in prefix order.
        ("stewardship_accounts", "0050_configuration_palette"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
