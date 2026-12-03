"""Forward migration: Send to the rest after a reminder's date (#2563).

Its SQL is the frozen file ``schema/migrations/0211_resend_after_reminder.sql``
(prefix 0211 in the repository-wide file sequence; renumbered at train time
if the sequence moved), read whole and never parsed. It replaces the
paused-delivery resume plan (``stewardship_delivery_family_recovery``) so a
stopped reminder's resend due at once is owed only to Families whose
invitation was delivered before the reminder's own time: it
materializes nothing for the others and skips an existing occurrence as
``invitation_after_reminder``, as Family planning does. The file ends with
a DO block that refuses to commit unless the new view is installed with
its summary and grants unchanged. No model changes, so there are no state
operations. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0211_resend_after_reminder.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, which also installs the
        # previous frozen file (0210): the app keeps one leaf and the files
        # apply in prefix order. The campaigns app's 0208 made the view
        # this replaces.
        ("stewardship_jobs", "0045_testing_pause"),
        ("stewardship_campaigns", "0022_family_send_stop"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
