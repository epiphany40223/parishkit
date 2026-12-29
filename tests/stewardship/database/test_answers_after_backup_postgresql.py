"""The list of the answers that a restore loses, as its guide prints it (#4222).

The statements are read from docs/guides/stewardship-answers-after-backup.md and
run as psql runs them, so the guide can't drift from the schema.
"""

import re
from pathlib import Path

import pytest
from django.db import connection

from parishkit.stewardship.responses.models import Submission

from .response_builders import activate_response_service
from .test_response_metrics_postgresql import (
    funnel,  # noqa: F401
    live_login,
    respond,
)

pytestmark = pytest.mark.django_db(transaction=True)
ROOT = Path(__file__).resolve().parents[3]
GUIDE = ROOT / "docs/guides/stewardship-answers-after-backup.md"


def listed(set_name):
    """The guide's list for the backup set ``set_name``: (DUID, time) rows."""
    begin, query, end = re.findall(r'(?s) -c "([^"]+)"', GUIDE.read_text())
    assert (begin, end) == ("BEGIN TRANSACTION READ ONLY", "COMMIT")
    assert query.count("$") == query.count("$SET") == 1
    with connection.cursor() as cursor:
        cursor.execute(begin)
        try:
            cursor.execute(query.replace("$SET", set_name))
            return cursor.fetchall()
        finally:
            cursor.execute(end)


def next_second():
    """Wait for a new second, and name a set that begins in it as a backup does."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_sleep(1.05)")
        cursor.execute("SELECT clock_timestamp() AT TIME ZONE 'UTC'")
        return f"{cursor.fetchone()[0]:%Y%m%dT%H%M%SZ}"


def test_the_list_holds_each_family_that_answered_since_the_backup_began(
    funnel,  # noqa: F811
):
    """Live answers only, each Family once with its newest, none from before."""
    harness, _ = funnel
    first = next_second()
    respond(harness)
    assert Submission.objects.get().mode == "test"
    assert listed(first) == []

    harness = activate_response_service(harness)
    respond(live_login(harness, 14))
    second = next_second()
    respond(live_login(harness, 11))
    respond(live_login(harness, 12))
    respond(live_login(harness, 11))
    third = next_second()

    newest = {
        row.family.family_duid: f"{row.submitted_at:%Y-%m-%d %H:%M:%S} UTC"
        for row in Submission.objects.select_related("family").order_by("submitted_at")
    }
    assert listed(second) == [(duid, newest[duid]) for duid in (12, 11)]
    assert listed(first) == [(duid, newest[duid]) for duid in (14, 12, 11)]
    assert listed(third) == []
