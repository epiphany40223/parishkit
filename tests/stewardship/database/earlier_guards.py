"""Put a later migration's change back, so an earlier file's own check can run.

A frozen migration ends with a DO block that compares the schema with what
that file installed. Its tests run the block on today's schema, so a later
file that changes the same object would fail the block for a reason the test
is not about. Frozen files never change; the test puts the earlier state
back instead, inside a transaction it rolls back.
"""

import re
from pathlib import Path

from django.db import connection

_FILES = Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema"

# 0232 (#3151) moved the DELETE of these append-only guards to a retention
# trigger. Its own text says which, so this list cannot drift from it.
_MOVED = re.findall(
    r"^CREATE TRIGGER (\w+_guard) BEFORE INSERT OR UPDATE ON public\.(\w+)\n"
    r"    FOR EACH ROW EXECUTE FUNCTION public\.(\w+)\(\);$",
    (_FILES / "migrations/0232_testing_review_cleanup.sql").read_text(encoding="utf-8"),
    re.M,
)
assert len(_MOVED) == 16


def put_back_delete_guards(cursor):
    """Make each guard 0232 narrowed refuse DELETE itself again, as before it.

    The files up to 0231 declare these triggers BEFORE INSERT OR UPDATE OR
    DELETE, and their DO blocks require that. Call it first in a transaction
    that is rolled back: it changes the installed triggers.
    """
    assert connection.in_atomic_block, "the caller rolls this back"
    for guard, table, function in _MOVED:
        cursor.execute(
            f"DROP TRIGGER {table}_retention ON public.{table};"
            f"DROP TRIGGER {guard} ON public.{table};"
            f"CREATE TRIGGER {guard} BEFORE INSERT OR UPDATE OR DELETE "
            f"ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.{function}()"
        )


# The pledge functions 0238 (#3151) gave an answers scope, which the checks of
# the earlier pledge files read.
PLEDGES = (
    "stewardship_pledge_review_states_v1",
    "stewardship_pledge_stages_v1",
    "stewardship_pledge_review_guard_v1",
    "stewardship_pledge_refresh_items_v2",
    "stewardship_pledge_open_check_guard_v1",
)


def definition_before(number, name):
    """``name``'s newest definition in a frozen file before ``number`` (its
    four digits), as a statement that replaces it, with the SECURITY DEFINER
    that replacing a function drops."""
    files = sorted(
        path for path in (_FILES / "migrations").glob("*.sql") if path.name < number
    )
    for path in reversed(files):
        found = re.findall(
            rf"^CREATE (?:OR REPLACE )?FUNCTION ((?:public\.)?{name}\("
            r".*?(\$\w*\$).*?\2[^;]*;)",
            path.read_text(encoding="utf-8"),
            re.M | re.S,
        )
        if found:
            statement = f"CREATE OR REPLACE FUNCTION {found[-1][0]}"
            definer = re.search(
                rf"^ALTER FUNCTION (?:public\.)?{name}\([^)]*\) SECURITY DEFINER;",
                path.read_text(encoding="utf-8"),
                re.M,
            )
            return statement + (f"\n{definer[0]}" if definer else "")
    raise AssertionError(f"{name} is defined nowhere before {number}")


def put_back_0238(cursor, names=PLEDGES):
    """Install ``names`` (the pledge selections and guards) as before 0238.

    The closing checks of the files up to 0234 read those bodies. Call it
    first in a transaction that is rolled back.
    """
    assert connection.in_atomic_block, "the caller rolls this back"
    for name in names:
        cursor.execute(definition_before("0238", name))
