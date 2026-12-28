"""Forward migration: a half-applied old settings change can be failed (#4098).

Its SQL is the frozen file ``schema/migrations/0291_free_old_change.sql`` (prefix 0291
in the repository-wide file sequence), read whole and never parsed. It replaces one
function, ``stewardship_request_checkpoint_v2``: the configuration installer may fail a
change that a release before #4091 left at ``yaml_activated`` and that can't be applied
any more. The file ends with a DO block that refuses to commit unless the function is
installed as written, with its owner, grants and settings unchanged. No row changes.
Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0291_free_old_change.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The accounts app's previous migration, so the app keeps one leaf.
        ("stewardship_accounts", "0051_campaign_setup_file"),
        # 0290's (#4074), so the files apply in prefix order.
        ("stewardship_campaigns", "0035_boundary_retry"),
        # The newest earlier body of the function: 0161's.
        ("stewardship_reports", "0041_report_conversion"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
