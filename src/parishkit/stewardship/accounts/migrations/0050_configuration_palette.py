"""Forward migration: the parish's colour palette (#3012).

Its SQL is the frozen file
``schema/migrations/0269_configuration_palette.sql`` (prefix 0269 in the
repository-wide file sequence), read whole and never parsed. It adds a check
to ``stewardship_configuration_version``: a palette in a document's parish
values is one of the six palettes' codes. The value has no column of its own
(``AppliedConfigurationVersion.palette`` says why). The file ends with a DO
block that refuses to commit unless the check is installed as declared and no
existing document has a palette. The state operation records the check in
Django's model state, so ``makemigrations --check`` stays clean. Reversing
needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations, models
from django.db.models.lookups import In

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0269_configuration_palette.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_accounts", "0049_recover_designated_staff"),
        # The migration that installs the previous frozen file (0268, #3717), so
        # the files apply in prefix order.
        ("stewardship_responses", "0051_gender_as_word"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.AddConstraint(
                    model_name="appliedconfigurationversion",
                    constraint=models.CheckConstraint(
                        condition=In(
                            models.Func(
                                models.F("canonical_document"),
                                template="(%(expressions)s"
                                " #> '{sections,parish,0,values,palette}')::text",
                                output_field=models.TextField(),
                            ),
                            (
                                '"teal"',
                                '"blue"',
                                '"burgundy"',
                                '"green"',
                                '"purple"',
                                '"brown"',
                            ),
                        ),
                        name="configuration_palette",
                    ),
                ),
            ],
        )
    ]
