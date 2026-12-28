"""Forward migration: a skipped reminder may be made again for its Family (#4056).

Its SQL is the frozen file ``schema/migrations/0289_reminder_again.sql`` (prefix 0289 in
the repository-wide file sequence), read whole and never parsed. It replaces two
functions. ``stewardship_initial_recovery_valid_v1``, which the occurrence guard asks
before it takes a fresh attempt, admits besides an invitation a reminder that was
skipped, never tried, because its Family could not be emailed.
``stewardship_restore_hold_candidates_v1`` holds such a reminder in a Restore review,
since the lost history may have sent it. The file ends with a DO block that refuses to
commit unless both are installed as written, with owners, grants and settings
unchanged. No row changes. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0289_reminder_again.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, so the app keeps one leaf.
        ("stewardship_campaigns", "0033_going_live_changes"),
        # 0288 (#4052), so that the files apply in prefix order.
        ("stewardship_jobs", "0060_families_lost"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
