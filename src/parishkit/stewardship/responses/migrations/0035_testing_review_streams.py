"""Forward migration: Pledges, Limitations and Additional information can be
reviewed in Testing (#3151 slice 3, part 2).

Its SQL is the frozen file ``schema/migrations/0238_testing_review_streams.sql``
(prefix 0238 in the repository-wide file sequence), read whole and never
parsed. It gives the pledge stage selections and the Additional information
selection scoped twins, which the live ones read through, and replaces the
three streams' guards, the refresh's pledge selection and the submission
guards so a Testing answer is reviewed, checked and replaced among its own
rehearsal's answers only, under the rule 0235 installed
(``stewardship_answers_open_v1``). The report emails' and the export's
readers of a rehearsal's Additional information requests (0236's and
0237's) read its stored requests as the live ones are read, with the text
sent before 0238 beside them. It ends with a DO block that refuses to
commit unless all of it is installed as declared. No model changes, so there
is no state operation. Reversing needs its own forward migration, so, like
the baseline, it has no reverse operation.

It lives in the responses app and depends on the migration that installs
0235, whose rule it asks, and on the one that installs the previous frozen
file (0237, the campaigns app's 0029), so the files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0238_testing_review_streams.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_responses", "0034_testing_review_actions"),
        # The migration that installs the previous frozen file (0237, #3151).
        ("stewardship_campaigns", "0029_testing_exports"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
