"""Report queries turn JIT off (#277, #322).

JIT is on at the database level, and compiling these large report queries cost
about 2.3 s per call at parish size while saving nothing.
"""

import pytest
from django.db import connection, transaction

from parishkit.stewardship.reports.statistics_selection import capture_statistics

pytestmark = pytest.mark.django_db(transaction=True)

REPORTS = (
    "stewardship_directory_report_v1",
    # The directory selection the application calls since #933.
    "stewardship_directory_report_v2",
    "stewardship_financial_report_v1",
    # The answers-scoped twins (#3151, migration 0234).
    "stewardship_financial_report_v2",
    "stewardship_limitations_report_v3",
    "stewardship_information_report_v1",
    # The browser-zone report day selection (#558, migration 0064).
    "stewardship_information_report_v2",
    "stewardship_limitations_report_v1",
    # The Limitations worklist's selection (#1685, migration 0126).
    "stewardship_limitations_report_v2",
    "stewardship_ministry_report_v1",
    "stewardship_ministry_report_v3",
)


def test_every_report_function_turns_jit_off():
    """Each report function pins jit=off beside its trusted search path."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT p.proname,p.proconfig FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid=p.pronamespace "
            "WHERE n.nspname='public' AND p.proname=ANY(%s)",
            [list(REPORTS)],
        )
        rows = dict(cursor.fetchall())
    assert rows.keys() == set(REPORTS)
    for name, options in rows.items():
        assert "jit=off" in options, name
        assert "search_path=pg_catalog, public, pg_temp" in options, name


@pytest.mark.usefixtures("jit_on")
def test_statistics_capture_turns_jit_off_only_for_its_transaction(
    response_service,
):
    """SET LOCAL joins the caller's transaction and never leaks to the session."""

    def jit():
        """The connection's current jit setting."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('jit')")
            return cursor.fetchone()[0]

    session = jit()
    assert session == "on"
    with transaction.atomic():
        capture_statistics(response_service.campaign.pk)
        assert jit() == "off"
    assert jit() == session
    # In autocommit the capture opens its own transaction for the setting.
    capture_statistics(response_service.campaign.pk)
    assert jit() == session
