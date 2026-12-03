"""Forward migration: Testing uses each Family's real code and link, and the
rehearsal credentials retire (#205, code PR 2).

Its SQL is the frozen file ``schema/migrations/0215_testing_credentials.sql``
(prefix 0215 in the repository-wide file sequence), read whole and never
parsed. It admits Testing mail in the outbox's production credential
namespace, proves the real code and link at Testing sign-in and Open form,
checks Testing mail against the active link generation, and drops
``stewardship_rehearsal_credential``, ``stewardship_rehearsal_code_mac`` and
``stewardship_rehearsal_reservation`` with their rows and the trigger
functions only they used. It refuses to run while a go-live is in progress
or a Testing message in the rehearsal namespace is ``submitting`` or
``delivery_unknown``, and ends with a DO block that refuses to commit unless
all of it is installed as declared. The state operations drop the three
models; ``stewardship_jobs.0048_testing_credentials`` records the outbox's
new constraints. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0215_testing_credentials.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration (0212, #2574).
        ("stewardship_campaigns", "0023_draft_links"),
        # The migration that installs the previous frozen file on main
        # (0214, #2637), so the frozen files apply in prefix order.
        ("stewardship_jobs", "0047_backup_key_change_once"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.DeleteModel(name="RehearsalCodeFingerprint"),
                migrations.DeleteModel(name="RehearsalCodeReservation"),
                migrations.DeleteModel(name="RehearsalCredential"),
            ],
        ),
    ]
