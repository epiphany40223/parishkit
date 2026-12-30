"""The right that the release after v1.61.0 added without a migration (#4342),
and an older one that stands for a right to run a function (#4403).

The runbook ("When a release added only rights") takes the first back as its
example. For a function it gives only the form, with ``LOGIN`` and
``NAME(TYPES)`` to fill in: a real name, pasted, would take a right that every
release needs.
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

FUNCTION_LOGIN = "pk_stewardship_web"
FUNCTION = "stewardship_address_people_v1(text, uuid)"
FUNCTION_ADDED = f"{FUNCTION_LOGIN} function {FUNCTION} EXECUTE"
FUNCTION_REVOKE = f"REVOKE EXECUTE ON FUNCTION public.{FUNCTION} FROM {FUNCTION_LOGIN};"
# How the operator sees that it is gone: f.
FUNCTION_HELD = (
    f"SELECT has_function_privilege('{FUNCTION_LOGIN}', 'public.{FUNCTION}', "
    "'EXECUTE');"
)
