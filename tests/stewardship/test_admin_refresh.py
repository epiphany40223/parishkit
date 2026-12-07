"""The full refresh facts ``status`` and ``integration show`` print.

``admin_refresh.refresh_fields`` is all that remains of the retired
``refresh start`` and ``refresh status`` commands (#2780); the Source
refresh page's own suites cover the page.
"""

from parishkit.stewardship import admin_refresh
from parishkit.stewardship.source.refresh_status import FullRefreshStatus

# The shared members, in the order the documents print them.
SOURCE = (
    "full_succeeded_at",
    "full_failed_at",
    "full_failed_task_id",
    "full_running",
    "frequency",
    "next_full_at",
    "full_started_at",
    "data_as_of",
    "connection",
    "connection_at",
    "overdue_full_at",
    "out_of_date",
    "late_minutes",
    "held_for_send",
    "resume_at",
    "catching_up",
)


def test_the_refresh_facts_are_the_shared_members():
    """``refresh_fields`` gives exactly the shared refresh members, in order."""
    refresh = FullRefreshStatus(None, None, False)
    assert tuple(admin_refresh.refresh_fields(refresh)) == SOURCE
