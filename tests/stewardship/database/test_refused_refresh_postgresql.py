"""ParishSoft's new data is refused: what the lists and the preview say (#4463).

Under the real web login: the lists that wait for a refresh say so to Staff while
a full refresh is refused, a Ministry leader's list doesn't, and the notice's
status settles once data is in. The page's own re-read is audited as automatic.
And how many memberships had ended when the refresh was refused, by the
campaign's day. The refusal is seeded with the guards off, as in
test_accept_once_postgresql.py; real refusals are in
test_source_drop_acceptance_postgresql.py.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.refused_refresh import refused_data_time
from parishkit.stewardship.source.models import SourceCurrent
from parishkit.stewardship.system_health import _ended_memberships

from .task_logins import task_login
from .test_accept_once_postgresql import refusal
from .test_ministry_count_links_postgresql import signed_in_as
from .test_renewals_postgresql import ROUTE, answered, refresh, staff_browser
from .test_report_workspace_postgresql import read

pytestmark = pytest.mark.django_db(transaction=True)

NOTICE = b"data-refused-refresh"
STATUS = "admin:refused_refresh_status"
PASSIVE = {"HTTP_X_PARISHKIT_READ": "passive"}


def test_the_lists_say_so_until_data_is_in(response_service, google):
    """Each list Staff may open; then a refresh finishes, and the status that an
    open page reads says so."""
    harness, _duid = answered(response_service)
    browser = staff_browser(harness, google)
    names = ("memberships_to_renew", "ministry_report", "census_changes")
    pages = [reverse(f"admin:{name}") for name in names]

    def shown():
        """Whether each list has the notice."""
        answers = [read(browser, page) for page in pages]
        assert {response.status_code for response, _ in answers} == {200}
        return [NOTICE in body for _, body in answers]

    assert shown() == [False, False, False]
    refusal()
    assert shown() == [True, True, True]
    status = reverse(STATUS) + "?reread=1"
    since = SourceCurrent.objects.get().snapshot.started_at
    _, body = read(browser, status, **PASSIVE)
    assert NOTICE in body and f'datetime="{since.isoformat()}"'.encode() in body
    refresh(harness, "2100-12-31")
    views = AuditEvent.objects.count()
    _, body = read(browser, status, **PASSIVE)
    assert NOTICE not in body and b"data-live-pending" not in body
    assert b"data-reread" in body
    # The status is no view; the page's own re-read is one, marked automatic.
    assert AuditEvent.objects.count() == views
    assert shown() == [False, False, False]
    read(browser, ROUTE, **PASSIVE)
    events = AuditEvent.objects.filter(event_type="memberships_to_renew_viewed")
    marks = [each.auditcontext.context.get("automatic") for each in events]
    assert marks.count(True) == 1 and marks.count(None) == len(marks) - 1


def test_an_administrators_pledges_say_so_and_a_leaders_list_does_not(
    response_service, google
):
    """A leader types nothing into ParishSoft and never sees Entered by hand."""
    harness, _duid = answered(response_service, commitment=True)
    refusal()
    admin, _ = signed_in_as(harness, google, "keeper@example.org", ["administrator"])
    response, body = read(admin, reverse("admin:pledges_to_enter"))
    assert response.status_code == 200 and NOTICE in body
    google[0]["sub"] = "synthetic-leader"
    refresh(harness, "2099-12-31", leaders={"leader@example.org": [4]})
    refusal()
    leader, _ = signed_in_as(harness, google, "leader@example.org", ["ministry_leader"])
    response, body = read(leader, reverse("admin:ministry_report"))
    assert response.status_code == 200 and NOTICE not in body
    assert read(leader, reverse(STATUS))[0].status_code == 403


def test_the_lists_pay_one_query_for_it(response_service):
    """Refused or not, on the web login."""
    refresh(response_service, "2099-12-31")
    for since in (False, True):
        if since:
            refusal()
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            CaptureQueriesContext(connection) as queries,
        ):
            assert (refused_data_time() is not None) is since
        assert len(queries) == 1


def test_memberships_have_ended_by_the_campaigns_day(response_service):
    """The last day still counts in the campaign's time zone, whatever the day is
    in UTC; the day after, both memberships with that end date have passed."""
    end = date(2055, 3, 10)
    refresh(response_service, end.isoformat(), pantry=True)
    campaign = response_service.campaign
    zone = ZoneInfo(campaign.active_configuration.timezone)
    midnight = datetime.combine(end + timedelta(days=1), time(), zone)
    total = SourceCurrent.objects.get().snapshot.counts["roster"]
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        last_day = _ended_memberships(midnight - timedelta(minutes=1))
        after = _ended_memberships(midnight)
    assert (last_day.total, after.total) == (total, total)
    assert after.passed - last_day.passed == 2
    assert (last_day.day, after.day) == (end, end + timedelta(days=1))
    assert after.left == total - after.passed
