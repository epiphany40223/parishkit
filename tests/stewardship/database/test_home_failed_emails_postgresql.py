"""Home leads from failed background tasks to the failed emails among them (#4415).

Each test ends a real delivery task and reads Home and the Sent mail list its
link opens on the web login: the link shows exactly when that list has the
email. The line's words are in ``test_home_page``. See the admin-portal spec,
"Home page".
"""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.accounts.admin_dashboard import failed_work
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.models import TaskRun

from .auth_builders import auth_service, google, signed_in  # noqa: F401
from .campaign_builders import campaign_clock
from .task_logins import task_login
from .taskrun_builders import act, new
from .test_delivery_resolution_postgresql import failed_delivery, resolve
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_policy_postgresql import user
from .test_sent_mail_postgresql import listed, sent_mail
from .test_stuck_mail_postgresql import end_run

pytestmark = pytest.mark.django_db(transaction=True)

LINK = '<a href="/admin/mail/sent/?state=permanent_failure">See failed emails</a>'
TASKS = "1 background task failed in the past 24 hours."


def due():
    """When the invitation is due."""
    return ScheduleDefinition.objects.get().current_revision.due_at


def leads(browser, message):
    """Whether Home links the failed emails; the list it opens must agree."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response = browser.get("/admin/")
    assert response.status_code == 200
    home = response.content.decode()
    # The email's task stays failed, whatever became of the email.
    assert TASKS in home
    status, html = sent_mail(browser, state="permanent_failure")
    assert status == 200
    assert (LINK in home) is bool(listed(html, {message.pk}))
    return LINK in home


@pytest.mark.parametrize(
    ("status", "linked"),
    [
        (Status.PERMANENT, True),
        # Its task failed before the email was sent: Failed too.
        (None, True),
        # Not sure it arrived has a warning of its own on every page.
        (Status.UNKNOWN, False),
    ],
    ids=["refused", "before-it-was-sent", "not-sure"],
)
def test_the_link_shows_when_sent_mail_lists_the_email_as_failed(
    family_mail,  # noqa: F811
    google,  # noqa: F811
    status,
    linked,
):
    """A failed email is reached from Home; an uncertain one isn't Failed."""
    with campaign_clock(due()):
        message = failed_delivery(family_mail, status)
        browser, _ = signed_in()
        assert leads(browser, message) is linked


@pytest.mark.parametrize(
    ("status", "action"),
    [(Status.PERMANENT, "retry_failed"), (Status.UNKNOWN, "accept")],
)
def test_no_link_once_the_email_is_no_longer_failed(
    family_mail,  # noqa: F811
    google,  # noqa: F811
    status,
    action,
):
    """Sent again, or found to have arrived: the task that failed still
    counts, but no email is listed as Failed."""
    principal = user("admin@example.org")
    with campaign_clock(due()):
        message = failed_delivery(family_mail, status)
        resolve(family_mail, principal, message, action)
        browser, _ = signed_in()
        assert leads(browser, message) is False


def test_a_later_try_that_failed_brings_the_link(family_mail):  # noqa: F811
    """The email names its task's first run; when only a later run of that task
    failed in the past 24 hours, it still leads to the email."""
    principal = user("admin@example.org")
    with campaign_clock(due()):
        message = failed_delivery(family_mail, Status.PERMANENT)
        resolve(family_mail, principal, message, "retry_failed")
        end_run(message.pk)
    first = TaskRun.objects.get(pk=message.task_id)
    later = first.updated_at + timedelta(hours=24, microseconds=1)
    assert failed_work("testing", later) == {"failed_tasks": 1, "failed_emails": True}


def test_only_a_counted_task_of_the_sites_mode_brings_the_link(
    family_mail,  # noqa: F811
):
    """An older failed email doesn't, nor one of the other mode, whose list the
    link doesn't open; and without a failed task no email is looked for."""
    now = database_now()
    with CaptureQueriesContext(connection) as queries:
        found = failed_work("testing", now)
    assert found == {"failed_tasks": 0, "failed_emails": False}
    assert len(queries) == 1
    with campaign_clock(due()):
        message = failed_delivery(family_mail, Status.PERMANENT)
    # Another task fails later, so a day after the email's only it counts.
    act(act(new(), "claim"), "permanent_failure")
    failed_at = TaskRun.objects.get(pk=message.task_id).updated_at
    day = failed_at + timedelta(hours=24)
    assert message.mode == "testing"
    assert failed_work("testing", day) == {"failed_tasks": 2, "failed_emails": True}
    assert failed_work("production", day) == {
        "failed_tasks": 2,
        "failed_emails": False,
    }
    later = day + timedelta(microseconds=1)
    assert failed_work("testing", later) == {
        "failed_tasks": 1,
        "failed_emails": False,
    }
