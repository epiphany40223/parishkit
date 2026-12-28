"""A report email never reaches somebody who is being removed (#4144).

An Administrator takes a person out of a report, or off the Users page, and the
change is not applied yet. Whatever makes one of the report's emails go out
meanwhile (the mail sender's own next try, Retry report work, Resume, or "Yes, send
it again"), the email to that person waits. It is cancelled once the change is
applied, and goes out if the change is withdrawn; the other recipients get theirs at
once. The mail sender, the installer, the pages and the web login are the real ones;
only the mail service is a stand-in.
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

from uuid import uuid4

import pytest
from django.db import connection
from django.urls import reverse

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.configuration_requests import cancel_request
from parishkit.stewardship.accounts.user_changes import plan_changes
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import delivery_reads
from parishkit.stewardship.jobs.family_mail_delivery_tasks import preparation_attempts
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import TaskNotAdmitted
from parishkit.stewardship.jobs.storage import _status as task_status
from parishkit.stewardship.reports.report_email_models import ReportEmailRecipient

from .auth_builders import auth_service, google, unguarded  # noqa: F401
from .campaign_builders import campaign_clock
from .family_mail_builders import deliver
from .report_builders import (
    WEEKLY_INSTANT,
    add_digest,
    edit_report,
    execute,
    fake_provider,
    messages,
    prepare_due,
    produce,
    set_user,
)
from .task_logins import task_login
from .taskrun_builders import act
from .test_change_waits_postgresql import install, recorded
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import production
from .test_report_delivery_postgresql import submit
from .test_resume_waits_postgresql import aged, plain
from .test_send_by_hand_waits_postgresql import (
    COUNCIL,
    LEAVING,
    SECOND,
    Site,
    run_reports,
)

pytestmark = pytest.mark.django_db(transaction=True)

ADMIN = "admin@example.org"
EVERYONE = {ADMIN, SECOND, COUNCIL}
NEW_ADDRESS = {"email": "new@example.org", "name": "New", "role": "administrator"}
CONTROLS = reverse("admin:delivery_control")
WAITS = "It waits because a change to the report or to Users that takes this"
SHORT = "Waits for a change that takes this recipient off the report"


def unreadable(*email):
    """The stored settings can't be read."""
    raise ConfigError("synthetic")


class Mail(Site):
    """A weekly report to two Administrators and one outside address, on its day."""

    def __init__(self, harness, path, monkeypatch):
        """Add the report and the second Administrator."""
        self.path, self.monkeypatch = path, monkeypatch
        store = harness.service.store
        self.report = add_digest(store, harness.campaign, weekly=True)
        edit_report(
            store,
            self.report,
            recipients=[{"group": "administrators"}, {"address": COUNCIL}],
        )
        set_user(store, SECOND, "administrator", name="Second, Admin")
        super().__init__(harness)

    def prepared(self):
        """Make the report that is due; its emails by address."""
        prepare_due()
        return self.emails()

    def emails(self):
        """The report's newest email to each address, as stored now."""
        rows = ReportEmailRecipient.objects.filter(outbox__isnull=False)
        rows = rows.select_related("outbox").order_by("outbox__created_at")
        return {row.address: row.outbox for row in rows}

    def send(self, status=Status.ACCEPTED):
        """The mail sender takes every email that has no outcome yet, as if its next
        try were due; the addresses that the mail service was given."""
        waiting = list(messages().filter(state__in=("pending", "retry_wait")))
        with unguarded(), connection.cursor() as cursor:
            for table, column in (("task_run", "root_id"), ("outbox_message", "id")):
                keys = [m.task_id if column == "root_id" else m.pk for m in waiting]
                cursor.execute(
                    f"UPDATE stewardship_{table} SET not_before=clock_timestamp() "
                    f"WHERE {column} = ANY(%s) AND state IN ('queued','pending',"
                    "'retry_wait')",
                    [keys],
                )
        with fake_provider(self.monkeypatch, status=status) as sent:
            for message in waiting:
                deliver(self.harness, self.path, message)
        return {address for mail in sent for address in mail.recipients}

    def remove(self, how):
        """Confirm a removal, not applied yet; its request and who is removed: from
        the report, or from Users, also with a new address (``moved``) or by a new
        ``role``."""
        if how == "report":
            values = [{"group": "administrators"}]
            return self.change(self.report, recipients=values), COUNCIL
        records = self.store.active().document()["sections"]["login_rules"]
        [record] = [row["id"] for row in records if row["values"]["email"] == SECOND]
        patch = [{"operation": "remove", "section": "login_rules", "id": record}]
        if how == "role":
            _, patch = plan_changes(records, [{"id": record, "role": "staff"}])
        elif how == "moved":
            _, added = plan_changes(records, [NEW_ADDRESS])
            patch += added
        return recorded(self.store, patch), SECOND

    def withdraw(self, change):
        """The Administrator takes the change back before it is applied."""
        cancel_request(
            request_id=change,
            actor_id=self.admin.pk,
            expected_sequence=1,
            correlation_id=uuid4(),
        )

    def page(self, email):
        """The words of an email's page."""
        path = reverse("admin:delivery", args=[email.pk])
        return plain(self.get(path).content.decode())

    def control(self, action):
        """Pause or resume live mail through its preview."""
        values = {"action": f"preview_{action}", "reason": "Look at the report"}
        shown = self.post(CONTROLS, values)
        token = shown.context["control_token"]
        return self.post(CONTROLS, {"action": "confirm", "preview": token})


@pytest.fixture
def mail(dispatch_worker, auth_service, google, monkeypatch):
    """The live report on its day, not made yet."""
    harness, path = dispatch_worker
    with campaign_clock(WEEKLY_INSTANT):
        yield Mail(production(harness), path, monkeypatch)


@pytest.mark.parametrize("how", ["report", "users", "moved", "role"])
def test_the_next_try_waits_and_ends_with_the_removal(mail, how):
    """The mail service was busy at the first try. The next one leaves out who is
    being removed, however long that takes, and spends none of its tries."""
    before = mail.prepared()
    assert mail.send(Status.TRANSIENT) == EVERYONE
    change, gone = mail.remove(how)
    assert mail.send() == EVERYONE - {gone}, "it went to who is being removed"
    email = mail.emails()[gone]
    assert (email.state, email.attempt) == ("retry_wait", 1)
    aged(21)
    for _ in range(6):
        assert mail.send() == set()
    run = TaskRun.objects.get(root_id=email.task_id)
    assert run.state == "retry_wait" and preparation_attempts(task_status(run)) == 1
    assert WAITS in mail.page(email)
    assert SHORT in plain(mail.get(reverse("admin:deliveries")).content.decode())
    # The email doesn't hold the change that it waits for.
    assert install(mail.store, change).state == "applied"
    assert mail.send() == set()
    email.refresh_from_db()
    reason = "schedule_replaced" if how == "report" else "recipient_revoked"
    assert (email.state, email.reason) == ("cancelled", reason)
    assert before[gone].pk == email.pk
    said = "the report was changed" if how == "report" else "no longer a recipient"
    assert said in mail.page(email)


@pytest.mark.parametrize("ended", ["withdrawn", "refused"])
def test_the_next_try_goes_on_when_the_removal_is_not_made(mail, ended):
    """Nobody is removed after all: the Administrator takes the change back, or the
    installer refuses it, since another change was applied first."""
    mail.prepared()
    mail.send(Status.TRANSIENT)
    records = mail.store.active().document()["sections"]["login_rules"]
    _, other = plan_changes(records, [NEW_ADDRESS])
    other = recorded(mail.store, other)
    change, gone = mail.remove("users")
    assert gone not in mail.send()
    if ended == "withdrawn":
        mail.withdraw(change)
    else:
        assert install(mail.store, other).state == "applied"
        assert install(mail.store, change).failure_code == "stale_base"
    assert mail.send() == {gone}
    assert mail.emails()[gone].state == "delivered"


@pytest.mark.parametrize("how", ["report", "users"])
def test_retry_report_work_reaches_everybody_else(mail, how):
    """The report's own making failed on its day, and a person chooses Retry."""
    [status] = produce()
    failed = act(act(status, "claim"), "permanent_failure")
    change, gone = mail.remove(how)
    values = {"command_id": str(uuid4())}
    if how == "report":
        # Any change to the report itself holds this retry for 20 minutes.
        aged(21)
        values["despite"] = str(change)
    path = reverse("admin:retry_report_email", args=[failed.run_id])
    assert mail.post(path, values).status_code == 302
    execute(task_status(TaskRun.objects.get(parent_id=failed.run_id)))
    assert mail.send() == EVERYONE - {gone}, "it went to who is being removed"
    assert install(mail.store, change).state == "applied"
    assert mail.send() == set()
    assert mail.emails()[gone].state == "cancelled"


@pytest.mark.parametrize("made", ["scheduled", "by hand"])
def test_resume_reaches_everybody_else(mail, made):
    """The emails waited under a pause; a removal on Users doesn't hold Resume. A
    scheduled report is then made again, and one sent by hand goes out as it was."""
    if made == "scheduled":
        mail.prepared()
    else:
        assert mail.send_now(mail.report).status_code == 302
        run_reports()
    assert mail.emails().keys() == EVERYONE
    assert mail.control("pause").status_code == 302
    # Under a pause the mail sender doesn't even take them.
    with pytest.raises(TaskNotAdmitted):
        mail.send()
    change, gone = mail.remove("users")
    assert mail.control("resume").status_code == 302
    if made == "scheduled":
        mail.prepared()
    assert mail.send() == EVERYONE - {gone}, "it went to who is being removed"
    assert mail.emails()[gone].state == "pending"
    assert install(mail.store, change).state == "applied"
    assert mail.send() == set()
    assert mail.emails()[gone].state == "cancelled"


@pytest.mark.parametrize("how", ["report", "users"])
def test_an_unsure_email_is_not_sent_again_but_can_be_settled(mail, how):
    """Yes is unavailable with the reason, on the page and for a page drawn before
    the removal; No still settles the email, which the change may wait for."""
    emails = {
        address: submit(email, Status.UNKNOWN)
        for address, email in mail.prepared().items()
    }
    pages = {a: reverse("admin:delivery", args=[e.pk]) for a, e in emails.items()}

    def answer(address, choice, drawn=None):
        """Give this answer, from the page drawn before if ``drawn``."""
        values = drawn or mail.form(pages[address], f"answer-{choice}")
        values = {k: v for k, v in values.items() if k != "csrfmiddlewaretoken"}
        path = reverse("admin:delivery_resolve", args=[emails[address].pk])
        return mail.post(path, values | {"note": "Seen in the log"})

    drawn = {a: mail.form(path, "answer-resend") for a, path in pages.items()}
    assert all(drawn.values())
    _, gone = mail.remove(how)
    for minutes in (0, 21):
        aged(minutes)
        refused = answer(gone, "resend", drawn[gone])
        emails[gone].refresh_from_db()
        assert emails[gone].state == "delivery_unknown", "it goes to who is removed"
        assert refused.status_code == 409
        assert LEAVING in plain(refused.content.decode())
        assert mail.form(pages[gone], "answer-resend") is None
        assert LEAVING in mail.page(emails[gone])
    assert LEAVING not in mail.page(emails[ADMIN])
    # If the rule can't be read, the page is still shown, without a way to send.
    with mail.monkeypatch.context() as patch:
        patch.setattr(delivery_reads, "recipient_leaving", unreadable)
        assert mail.form(pages[ADMIN], "answer-resend") is None
        assert mail.form(pages[ADMIN], "answer-not_sent") is not None
    assert answer(ADMIN, "resend").status_code == 302
    assert answer(gone, "not_sent").status_code == 302
    emails[gone].refresh_from_db()
    assert emails[gone].state == "permanent_failure"


def test_in_testing_a_removal_holds_no_report_email(
    dispatch_worker, auth_service, google, monkeypatch
):
    """Every report email goes to the Testing recipient there."""
    harness, path = dispatch_worker
    with campaign_clock(WEEKLY_INSTANT):
        mail = Mail(harness, path, monkeypatch)
        mail.prepared()
        assert mail.send(Status.TRANSIENT) == {"test@example.org"}
        mail.remove("users")
        assert mail.send() == {"test@example.org"}
        assert {email.state for email in mail.emails().values()} == {"delivered"}


def test_the_mail_sender_reads_a_waiting_change_under_its_own_login(mail):
    """Its login reads neither the parish's settings nor a change's outcome tables
    beyond what this rule needs."""
    from parishkit.stewardship.accounts.change_waits import queued_documents
    from parishkit.stewardship.reports.report_email_cohort import leaving_recipients

    emails = mail.prepared()
    _, gone = mail.remove("users")
    keys = [email.pk for email in emails.values()]
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        assert len(queued_documents()) == 2
        assert leaving_recipients(keys) == {emails[gone].pk}
