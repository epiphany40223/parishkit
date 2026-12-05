"""Forward migration: the Ministry export capture refuses the packet (#2399).

Its SQL is the frozen file ``schema/migrations/0217_drop_packet_capture.sql``
(prefix 0217 in the repository-wide file sequence), read whole and never
parsed. It replaces the Ministry export capture trigger's function
(``stewardship_ministry_export_capture_v2``) in place without the removed
Follow-up packet (#2394), so a ``packet`` action or a ``ministries``
selection is refused as invalid parameters; the summary, join and leave
captures are unchanged, and ``stewardship_ministry_packet_v1`` stays for
the leave-request contacts. It ends with a DO block that refuses to commit
unless the new body is installed with its owner, grants and settings
unchanged. No model changes, so there are no state operations. Reversing
needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0217_drop_packet_capture.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The reports app's previous migration (frozen 0198), so the app
        # keeps one leaf, and the migration that installs the previous
        # frozen file (0216, #2561), so the files apply in prefix order.
        # #2561's migration already follows the jobs app's latest
        # (#2580's 0048), so the graph stays linear.
        ("stewardship_reports", "0057_ministry_edit_once"),
        ("stewardship_campaigns", "0025_carry_send_stop"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
