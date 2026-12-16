"""Forward migration: each Member card's answer, kept with a response (#3319).

Its SQL is the frozen file ``schema/migrations/0247_card_answers.sql`` (prefix
0247 in the repository-wide file sequence), read whole and never parsed. It
adds ``card_answers`` (NULL by default) to ``stewardship_submission`` with the
check that it is NULL or a JSON object, and ends with a DO block that refuses
to commit unless both are installed as declared and every existing response
reads NULL. The state operations record the column and check in Django's model
state, so ``makemigrations --check`` stays clean. Reversing needs its own
forward migration, so, like the baseline, it has no reverse operation.
"""

from pathlib import Path

from django.db import migrations, models
from django.db.models import F, Func, Value
from django.db.models.lookups import Exact

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0247_card_answers.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_responses", "0040_census_reports_taken_back"),
        # The migration that installs the previous frozen file (0246), so the
        # files apply in prefix order.
        ("stewardship_reports", "0066_household_order_names"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.AddField(
                    model_name="submission",
                    name="card_answers",
                    field=models.JSONField(null=True),
                ),
                migrations.AddConstraint(
                    model_name="submission",
                    constraint=models.CheckConstraint(
                        condition=models.Q(card_answers__isnull=True)
                        | Exact(
                            Func(
                                F("card_answers"),
                                function="jsonb_typeof",
                                output_field=models.TextField(),
                            ),
                            Value("object"),
                        ),
                        name="submission_card_answers_shape",
                    ),
                ),
            ],
        )
    ]
