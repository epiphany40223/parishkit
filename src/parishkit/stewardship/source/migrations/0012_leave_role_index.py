"""Forward migration: a leaving Member's role is found by an index (#4424).

Its SQL is the frozen file ``schema/migrations/0304_leave_role_index.sql`` (prefix
0304 in the repository-wide file sequence), read whole and never parsed. It creates
one index, on the Member key inside the roster's payload, as the By Ministry report
reads it, and ends with a DO block that refuses to commit unless exactly that is
installed. The state operation records the same index on the model, so
``makemigrations --check`` stays clean. Reversing needs its own forward migration.
"""

from pathlib import Path

import django.db.models.fields.json
import django.db.models.functions.comparison
from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0304_leave_role_index.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_source", "0011_unattributed_giving"),
        # The migration that installs the previous frozen file (0303, #4379), so
        # the files apply in prefix order.
        ("stewardship_reports", "0077_find_names"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.AddIndex(
                    model_name="sourceroster",
                    index=models.Index(
                        django.db.models.fields.json.KeyTextTransform(
                            "member_key",
                            django.db.models.functions.comparison.Cast(
                                "canonical", models.JSONField()
                            ),
                        ),
                        name="source_roster_payload_member",
                    ),
                ),
            ],
        )
    ]
