"""Forward migration: a cancelled end-date change names its author (#2919).

Its SQL is the frozen file ``schema/migrations/0225_cancel_event_author.sql``
(prefix 0225 in the repository-wide file sequence), read whole and never
parsed. It replaces ``stewardship_safe_context_v1`` (0222's body) so the
``action`` schema admits ``author_id``: the actor of the change request a
``campaign_end_date_cancelled`` event cancels, a UUID as every ``_id`` key,
so the entry names whose change was cancelled as well as who cancelled it
(#2874). The web process already writes action contexts, so no grant
changes. It ends with a DO block that refuses to commit unless it is
installed as declared with its grants unchanged. No model changes, so there
is no state operation. Reversing needs its own forward migration, so, like
the baseline, it has no reverse operation.

It lives in the audit app, which owns the audit context, and depends on the
migration that installs the newest earlier frozen file replacing this
function (0222, this app's 0013), so the replacements apply in prefix
order, and on the migration that installs the previous frozen file (0224,
the reports app's 0060), so all the frozen files apply in prefix order.
That puts it in the users swap's closure; the swap test puts its body back
after the reruns that bring back older ones.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0225_cancel_event_author.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The audit app's previous migration, which installs the previous
        # replacement of this function (0222, #2911), so the files apply in
        # prefix order.
        ("stewardship_audit", "0013_shifted_scan_reason"),
        # The migration that installs the previous frozen file (0224, #2922),
        # so the frozen files apply in prefix order.
        ("stewardship_reports", "0060_participation_unattributed_row"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
