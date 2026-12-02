"""Forward migration: Pause and resume mail in Testing (#531 Part 1).

Its SQL is the frozen file ``schema/migrations/0213_testing_pause.sql``
(prefix 0213 in the repository-wide file sequence; renumbered at train time
if the sequence moved), read whole and never parsed. It lets a pause hold
Testing mail: the outbox's pause-hold shape no longer requires the
production routing, the delivery-control inventory, guard, effect and
new-message hold act on the mail of the mode the deployment is in, the
campaign control admits a Testing draft's pause and resume, the outbox
state guard holds either routing and refuses to submit Testing campaign
and Ministry leader mail while paused, and Start go-live refuses a paused
campaign. In Production every replaced object behaves as before. The file
ends with a DO block that refuses to commit unless all of it is installed
as declared. The state operations record the constraint's new shape, so
``makemigrations --check`` stays clean. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0213_testing_pause.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration (frozen 0202), so the app keeps
        # one leaf.
        ("stewardship_jobs", "0043_family_signin_abuse_title"),
        # The migration that installs the previous frozen file, so the files
        # apply in prefix order.
        ("stewardship_accounts", "0045_drop_address_match"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="outboxmessage", name="outbox_pause_shape"
                ),
                migrations.AddConstraint(
                    model_name="outboxmessage",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            ("pause_hold", None),
                            models.Q(
                                ("campaign__isnull", False),
                                ("pause_version__gte", 1),
                                ("pause_version__isnull", False),
                                ("state__in", ["pending", "retry_wait"]),
                            ),
                            _connector="OR",
                        ),
                        name="outbox_pause_shape",
                    ),
                ),
            ],
        ),
    ]
