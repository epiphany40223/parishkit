"""What a person sends by hand never overtakes a confirmed change (#4129).

Send now of a report, a retry of failed preparation work on Background work and
Continue of a bulk action wait for a change to the campaign's email that is not
applied yet, as a failed email tried again does (#4122): the retry or the send
would go out with the old text, or to a recipient who was removed. Once the change
is overdue they only warn, so a stopped installer never holds mail for good.
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

import re
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts import change_waits
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import delivery_bulk
from parishkit.stewardship.jobs.family_mail_models import FamilyMailPreparation
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.storage import _status as task_status
from parishkit.stewardship.reports.report_email_models import (
    ReportEmailManualRequest,
    ReportEmailRecipient,
)
from parishkit.stewardship.reports.report_email_ownership import TASK_TYPE

from .auth_builders import auth_service, google, signed_in  # noqa: F401
from .campaign_builders import campaign_clock, complete_empty_catchup
from .report_builders import (
    DAILY_INSTANT,
    WEEKLY_INSTANT,
    add_digest,
    edit_report,
    execute,
    fail_preparation,
    messages,
    set_user,
    settle_messages,
)
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import task_login
from .taskrun_builders import act
from .test_change_waits_postgresql import corrected_text, install, recorded
from .test_family_mail_bulk_postgresql import families, plan, prepare_all  # noqa: F401
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import production
from .test_resume_waits_postgresql import (  # noqa: F401
    WAITS_TO_SEND,
    aged,
    bulk,
    plain,
    send,
    status_link,
)

pytestmark = pytest.mark.django_db(transaction=True)

COUNCIL = "council@example.net"
WAITING = "is waiting to be applied, and email sent now would go out without it."
OVERDUE = "has still not been applied. Email sent now goes out without it."


class Site:
    """The pages under the restricted web login."""

    def __init__(self, harness):
        """Sign the Administrator in."""
        self.harness, self.store = harness, harness.service.store
        self.browser, _ = signed_in()
        self.admin = PortalUser.objects.get(email="admin@example.org")

    def get(self, path):
        """A page."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            return self.browser.get(path)

    def post(self, path, values):
        """A form's post."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            return self.browser.post(
                path,
                values,
                HTTP_X_CSRFTOKEN=self.browser.cookies["pk_admin_csrf"].value,
                HTTP_ACCEPT="text/html",
            )

    def form(self, path, marker):
        """The fields of the page's form whose tag holds ``marker``, or None."""
        text = self.get(path).content.decode()
        for tag, body in re.findall(r"(?s)<form ([^>]*)>(.*?)</form>", text):
            if marker in tag:
                hidden = re.findall(r'name="([^"]+)" value="([^"]*)"', body)
                return dict(hidden)
        return None

    def change(self, identifier, **values):
        """Confirm a change of one report's values; its request."""
        return recorded(
            self.store,
            [
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(identifier),
                    "values": values,
                }
            ],
        )

    def send_now(self, identifier, values=None):
        """Send the report now, as the page drew it or with ``values``."""
        values = values or self.form(REPORTS, f"report-send-now-{identifier}")
        assert values is not None
        values.pop("csrfmiddlewaretoken", None)
        return self.post(
            reverse("admin:report_email_send_now"),
            values | {"report": str(identifier)},
        )


REPORTS = reverse("admin:report_emails")


def run_reports():
    """Prepare every report send that was let go; whom its emails go to."""
    for run in TaskRun.objects.filter(task_type=TASK_TYPE, state="queued"):
        execute(task_status(run))
    made = ReportEmailRecipient.objects.filter(outbox__isnull=False)
    return set(made.values_list("address", flat=True))


@pytest.fixture
def report(live_response_service, auth_service, google):
    """A live report to the Administrators and one outside address."""
    with campaign_clock(WEEKLY_INSTANT):
        harness = live_response_service
        identifier = add_digest(harness.service.store, harness.campaign, weekly=True)
        harness.campaign.refresh_from_db()
        complete_empty_catchup(harness.campaign, uuid4())
        edit_report(
            harness.service.store,
            identifier,
            recipients=[{"group": "administrators"}, {"address": COUNCIL}],
        )
        yield Site(harness), identifier


def test_send_now_waits_until_a_recipient_is_removed(report):
    """The recipient who was just removed doesn't get the report."""
    site, identifier = report
    drawn = site.form(REPORTS, f"report-send-now-{identifier}")
    change = site.change(identifier, recipients=[{"group": "administrators"}])
    answer = site.send_now(identifier, drawn)
    assert COUNCIL not in run_reports(), "a removed recipient got the report"
    assert answer.status_code == 409
    assert WAITING in plain(answer.content.decode())
    assert not ReportEmailManualRequest.objects.exists()
    # The page draws it unavailable, with the reason.
    page = site.get(REPORTS).content.decode()
    assert 'data-confirm-open="report-send-now-dialog"' not in page
    assert WAITING in page
    # Which change it is, and its status, stand under the list.
    assert WAITS_TO_SEND.format(held="") in plain(page)
    assert status_link(change) in page

    assert install(site.store, change).state == "applied"
    assert site.send_now(identifier).status_code == 302
    sent = run_reports()
    assert sent and COUNCIL not in sent


def test_retry_report_work_waits_for_the_corrected_report(
    live_response_service, auth_service, google
):
    """A report whose preparation failed is not made again with the old subject."""
    with campaign_clock(DAILY_INSTANT):
        harness = live_response_service
        complete_empty_catchup(harness.campaign, uuid4())
        failed = fail_preparation(harness)
        site = Site(harness)
        [identifier] = ScheduleDefinition.objects.filter(kind="report").values_list(
            "pk", flat=True
        )
        change = site.change(identifier, subject="Corrected")
        path = reverse("admin:retry_report_email", args=[failed.run_id])
        answer = site.post(path, {"command_id": str(uuid4())})
        run_reports()
        assert not messages().exists(), "the old report was made"
        assert answer.status_code == 409
        assert WAITING in plain(answer.content.decode())
        page = site.get(reverse("admin:background_task_page", args=[failed.run_id]))
        text = page.content.decode()
        assert WAITS_TO_SEND.format(held="") in plain(text)
        assert status_link(change) in text and path not in text
        assert install(site.store, change).state == "applied"


def test_retry_preparation_waits_for_the_corrected_invitation(
    family_mail, auth_service, google
):
    """An invitation whose preparation failed is not made with the old text."""
    harness = production(family_mail)
    definition = ScheduleDefinition.objects.get(kind="initial")
    with campaign_clock(definition.current_revision.due_at):
        plan()
        run = TaskRun.objects.filter(task_type="family_mail_prepare").first()
        act(act(task_status(run), "claim"), "permanent_failure")
        ticket = FamilyMailPreparation.objects.get(task_id=run.pk)
        target = ScheduleOccurrence.objects.get(pk=ticket.occurrence_id).target
        family = target.removeprefix("family:")
        site = Site(harness)
        change = recorded(site.store, corrected_text(definition))
        path = reverse("admin:retry_family_preparation", args=[run.pk])
        answer = site.post(path, {"command_id": str(uuid4())})
        if TaskRun.objects.filter(root_id=run.pk).count() > 1:
            prepare_all(harness)
        made = OutboxMessage.objects.filter(purpose="initial", family_id=family)
        assert not made.exists(), "the old invitation was made"
        assert answer.status_code == 409
        assert WAITING in plain(answer.content.decode())
        page = site.get(reverse("admin:background_task_page", args=[run.pk]))
        text = page.content.decode()
        assert WAITS_TO_SEND.format(held="") in plain(text)
        assert path not in text
        assert install(site.store, change).state == "applied"


def test_continue_waits_for_a_change_and_then_warns(send, monkeypatch):
    """A bulk Send again stopped halfway; the text is corrected before Continue."""
    failed = [send.refused() for _ in range(3)]
    send.settle()
    monkeypatch.setattr(delivery_bulk, "REQUEST_SECONDS", 0)
    path = reverse("admin:deliveries")
    review = bulk(send, *failed).context["review"]
    note = "Try them again"
    first = send.post(path, action="confirm", preview=review["token"], note=note)
    token = first.context["bulk_result"].token
    assert first.context["bulk_result"].remaining == 2

    def go_on():
        """Press Continue."""
        return send.post(path, action="continue", preview=token, note=note)

    change = send.correct()
    refused = go_on()
    assert refused.status_code == 409, "Continue said nothing of the change"
    # The first part was sent, and reading the page again loses its Continue.
    said = "Nothing more was sent. " + WAITS_TO_SEND.format(held="")
    left = "Then select the emails that are left again."
    assert f"{said} {left}" in plain(refused.content.decode())
    # Overdue, it warns, and what it warned of holds nothing back any more.
    aged(21)
    shown = go_on()
    assert shown.status_code == 200
    text = shown.content.decode()
    assert OVERDUE in plain(text) and status_link(change) in text
    token = shown.context["review"]["token"]
    aged(-21)
    done = send.post(path, action="confirm", preview=token, note=note)
    result = done.context["bulk_result"]
    assert (result.newly, result.skipped, result.remaining) == (1, 0, 1)
    token = result.token
    assert OVERDUE in plain(go_on().content.decode())


def test_send_now_goes_without_an_overdue_change_but_never_to_who_was_removed(report):
    """The installer is stopped. Send now warns and goes, and one sent now doesn't
    make the next wait again. A person who was removed still never gets it."""
    site, identifier = report
    before = site.form(REPORTS, f"report-send-now-{identifier}")
    change = site.change(identifier, subject="Corrected")
    aged(21)
    # A page drawn before the change said nothing of it.
    assert site.send_now(identifier, before).status_code == 409
    page = site.get(REPORTS).content.decode()
    # The dialog's warning stands apart from its words, and the page names it.
    [warning] = re.findall(r'data-confirm-warning="([^"]+)"', page)
    assert "still not been applied. Email sent now goes out without it." in warning
    [body] = re.findall(r'data-confirm-body="(It is sent now[^"]+)"', page)
    assert "applied" not in body
    assert OVERDUE in plain(page) and status_link(change) in page
    drawn = site.form(REPORTS, f"report-send-now-{identifier}")
    assert drawn["despite"] == str(change)
    assert site.send_now(identifier, drawn).status_code == 302
    assert run_reports() == {"admin@example.org", COUNCIL}
    settle_messages()
    assert "despite" in site.form(REPORTS, f"report-send-now-{identifier}")

    site.change(identifier, recipients=[{"group": "administrators"}])
    aged(21)
    drawn["command_id"] = str(uuid4())
    for values in (drawn, drawn | {"despite": str(change)}):
        answer = site.send_now(identifier, dict(values))
        assert answer.status_code == 409
        assert "takes a recipient out of it" in plain(answer.content.decode())
    assert "takes a recipient out of it" in site.get(REPORTS).content.decode()
    assert ReportEmailManualRequest.objects.count() == 1


def test_a_removed_user_holds_the_reports_of_the_group(report):
    """An Administrator taken off the Users page is a recipient by the group; the
    change to the users is no change to the campaign's email."""
    site, identifier = report
    store = site.store
    set_user(store, "second@example.org", "administrator", name="Second, Admin")
    [record] = [
        row["id"]
        for row in store.active().document()["sections"]["login_rules"]
        if row["values"]["email"] == "second@example.org"
    ]
    drawn = site.form(REPORTS, f"report-send-now-{identifier}")
    removal = [{"operation": "remove", "section": "login_rules", "id": record}]
    change = recorded(store, removal)
    assert site.send_now(identifier, drawn).status_code == 409
    assert not ReportEmailManualRequest.objects.exists()
    assert install(store, change).state == "applied"
    assert site.send_now(identifier).status_code == 302
    assert run_reports() == {"admin@example.org", COUNCIL}


def test_an_overdue_change_only_warns_a_retry(
    live_response_service, auth_service, google
):
    """The retry's page warns, and its form names the change it goes without."""
    with campaign_clock(DAILY_INSTANT):
        harness = live_response_service
        complete_empty_catchup(harness.campaign, uuid4())
        failed = fail_preparation(harness)
        site = Site(harness)
        [identifier] = ScheduleDefinition.objects.filter(kind="report").values_list(
            "pk", flat=True
        )
        change = site.change(identifier, subject="Corrected")
        aged(21)
        path = reverse("admin:retry_report_email", args=[failed.run_id])
        task = reverse("admin:background_task_page", args=[failed.run_id])
        assert site.post(path, {"command_id": str(uuid4())}).status_code == 409
        assert OVERDUE in plain(site.get(task).content.decode())
        values = site.form(task, path)
        assert values["despite"] == str(change)
        values.pop("csrfmiddlewaretoken", None)
        # What it warned of holds nothing back any more.
        aged(-21)
        assert site.post(path, values).status_code == 302
        run_reports()
        assert messages().exists()
        # Nor does the retried report start the 20 minutes again.
        aged(21)
        settle_messages()
        assert change_waits.mail_change(harness.campaign).overdue


def test_a_paused_campaigns_failed_report_can_be_retried(
    live_response_service, auth_service, google
):
    """Resume waits for the report too, and its page says to choose Retry report
    work: what that makes is held, so nothing goes out without the change."""
    with campaign_clock(DAILY_INSTANT):
        harness = live_response_service
        complete_empty_catchup(harness.campaign, uuid4())
        failed = fail_preparation(harness)
        site = Site(harness)
        [identifier] = ScheduleDefinition.objects.filter(kind="report").values_list(
            "pk", flat=True
        )
        controls = reverse("admin:delivery_control")
        shown = site.post(controls, {"action": "preview_pause", "reason": "Wrong"})
        token = shown.context["control_token"]
        answer = site.post(controls, {"action": "confirm", "preview": token})
        assert answer.status_code == 302
        site.change(identifier, subject="Corrected")
        path = reverse("admin:retry_report_email", args=[failed.run_id])
        assert site.post(path, {"command_id": str(uuid4())}).status_code == 302


def test_a_failed_send_now_waits_for_a_removed_user(report):
    """Its page doesn't offer a retry that the server refuses: no plain button for a
    change to the users, which is no change to the campaign's email, and no warning
    once a change of the report's own recipients is overdue."""
    site, identifier = report
    store = site.store
    set_user(store, "second@example.org", "administrator", name="Second, Admin")
    assert site.send_now(identifier).status_code == 302
    run = TaskRun.objects.get(task_type=TASK_TYPE, state="queued")
    act(act(task_status(run), "claim"), "permanent_failure")
    path = reverse("admin:retry_report_email", args=[run.pk])
    task = reverse("admin:background_task_page", args=[run.pk])
    assert site.form(task, path) is not None

    def held():
        """The page has no form and gives the reason the post is refused with."""
        page = site.get(task).content.decode()
        answer = site.post(path, {"command_id": str(uuid4())})
        assert path not in page and answer.status_code == 409
        for text in (page, answer.content.decode()):
            assert "takes a recipient out of it" in plain(text)

    [record] = [
        row["id"]
        for row in store.active().document()["sections"]["login_rules"]
        if row["values"]["email"] == "second@example.org"
    ]
    removal = [{"operation": "remove", "section": "login_rules", "id": record}]
    change = recorded(store, removal)
    held()
    assert install(store, change).state == "applied"
    assert site.form(task, path) is not None

    change = site.change(identifier, recipients=[{"group": "administrators"}])
    aged(21)
    page = site.get(task).content.decode()
    assert path not in page and OVERDUE not in plain(page)
    assert "takes a recipient out of it" in plain(page)
    values = {"command_id": str(uuid4()), "despite": str(change)}
    answer = site.post(path, values)
    assert answer.status_code == 409
    assert "takes a recipient out of it" in plain(answer.content.decode())


def test_in_testing_a_removed_recipient_holds_a_send_now_no_longer_than_any_change(
    response_service, auth_service, google
):
    """Every report email goes to the Testing recipient there, so nobody who was
    removed can get one: once overdue, the change is only warned of."""
    with campaign_clock(WEEKLY_INSTANT):
        harness = response_service
        identifier = add_digest(harness.service.store, harness.campaign, weekly=True)
        harness.campaign.refresh_from_db()
        edit_report(
            harness.service.store,
            identifier,
            recipients=[{"group": "administrators"}, {"address": COUNCIL}],
        )
        site = Site(harness)
        site.change(identifier, recipients=[{"group": "administrators"}])
        page = site.get(REPORTS).content.decode()
        assert WAITING in page
        aged(21)
        assert site.send_now(identifier).status_code == 302
