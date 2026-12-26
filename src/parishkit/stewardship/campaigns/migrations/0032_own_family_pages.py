"""Forward migration: a parish's own pages in the Family form (#1063).

Its SQL is the frozen file ``schema/migrations/0274_own_family_pages.sql`` (prefix
0274, assigned in the repository-wide file sequence), read whole and never parsed.
It adds the rule of which changes of a campaign's Family pages are allowed, lets a
live campaign change them under it, admits an own page's text, and adds the step
name ``own`` to the rank function and to the two checks of a step's name. It ends
with a DO block that refuses to commit unless exactly that is installed.

The state operations record the two checks. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0274_own_family_pages.sql"
)
SECTIONS = (
    "welcome",
    "own",
    "census",
    "members",
    "ministry",
    "financial",
    "closing",
    "additional",
    "review",
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_campaigns", "0031_resume_paused_reports"),
        # The migration that installs the previous frozen file, so the files apply
        # in prefix order.
        ("stewardship_reports", "0069_ministry_contacts_speed"),
    ]

    operations = [
        migrations.RunSQL(
            FROZEN_SQL.read_text(encoding="utf-8"),
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="familysession", name="family_presence_shape"
                ),
                migrations.AddConstraint(
                    model_name="familysession",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            presence_at__isnull=True, presence_section=""
                        )
                        | models.Q(
                            presence_at__isnull=False,
                            presence_at__gte=models.F("authenticated_at"),
                            presence_at__lt=models.F("expires_at"),
                            presence_section__in=SECTIONS,
                        ),
                        name="family_presence_shape",
                    ),
                ),
                migrations.RemoveConstraint(
                    model_name="familyengagement",
                    name="family_engagement_furthest_shape",
                ),
                migrations.AddConstraint(
                    model_name="familyengagement",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            furthest_section="", furthest_at__isnull=True
                        )
                        | models.Q(
                            furthest_section__in=SECTIONS, furthest_at__isnull=False
                        ),
                        name="family_engagement_furthest_shape",
                    ),
                ),
            ],
        )
    ]
