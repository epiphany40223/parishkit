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

# 0232 (#3151) moved the DELETE of these append-only guards to a retention
# trigger. Its own text says which, so this list cannot drift from it.
_MOVED = re.findall(
    r"^CREATE TRIGGER (\w+_guard) BEFORE INSERT OR UPDATE ON public\.(\w+)\n"
    r"    FOR EACH ROW EXECUTE FUNCTION public\.(\w+)\(\);$",
    (
        Path(__file__).resolve().parents[3]
        / "src/parishkit/stewardship/schema/migrations/0232_testing_review_cleanup.sql"
    ).read_text(encoding="utf-8"),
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
