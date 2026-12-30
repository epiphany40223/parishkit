"""The right that the release after v1.61.0 added without a migration (#4342).

The runbook ("When a release added only rights") takes it back as its example.
test_upgrade_check.py holds the runbook to these words, and
database/test_rights_only_rollback_postgresql.py runs them. They are here, and
not read from the runbook by the database test, because a database test that
names the runbook would make every change to it run the whole database group.
"""

LOGIN = "pk_stewardship_worker"
TABLE = "stewardship_submission"
COLUMN = "entered_by_id"
# The line that this right adds to fixtures/runtime-grants.txt, which is the
# whole difference from that file in v1.61.0.
ADDED = f"{LOGIN} column {TABLE}.{COLUMN} SELECT"
REVOKE = f"REVOKE SELECT ({COLUMN}) ON public.{TABLE} FROM {LOGIN};"
