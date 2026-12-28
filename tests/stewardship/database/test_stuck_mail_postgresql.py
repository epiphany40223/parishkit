"""An email that nothing will send without a person reads as Failed (#3734).

Its delivery task ended as failed before the mail service took the email, so
the outbox keeps it ``pending`` or ``retry_wait``. Each test ends a real
delivery task and reads one kind of email, or one place, as the restricted
logins do: Sent mail's list and filters, the email's page, the Mail queue,
the send's counts and history, both Timelines, System health, Report emails
and a Ministry leader's Last emailed. An email whose task is still tried by
itself is read beside it and is never Failed. Report emails' actions are
proved on the real reconciliation: Edit and Delete cancel the email for
good, and Send now and Pause are refused.
"""

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connection
from django.db.models import F
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship import mail_halt_clear, system_health
from parishkit.stewardship.accounts.delivery_control_commands import (
    inventory,
    read_inventory,
    shown_inventory,
)
from parishkit.stewardship.accounts.leader_emails import leader_rows
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.accounts.schedule_preview import (
    fingerprint,
    shown_summary,
    work_summary,
)
from parishkit.stewardship.accounts.schedule_table import status
from parishkit.stewardship.accounts.user_timelines import read_emails
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.family_schedule_planning import plan_family
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import operational_fanout
from parishkit.stewardship.jobs.delivery_metadata import matching
from parishkit.stewardship.jobs.delivery_reads import read_detail, read_listing
from parishkit.stewardship.jobs.delivery_resolution import RecipientLeaving
from parishkit.stewardship.jobs.delivery_states import DeliveryAction
from parishkit.stewardship.jobs.dispatch import claim_hint, execute_hint
from parishkit.stewardship.jobs.family_mail_dispatch import finish_submission
from parishkit.stewardship.jobs.leader_email_owner import leader_owner
from parishkit.stewardship.jobs.mail_queue import read_queue
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_dispatch import delivery_handler
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.jobs.stuck_mail import (
    SHOWN_STATE_SQL,
    is_stuck,
    shown_state,
)
from parishkit.stewardship.reports import (
    report_email_changes,
    report_email_views,
    timelines,
)
from parishkit.stewardship.reports.report_email_changes import IN_FLIGHT, open_send
from parishkit.stewardship.reports.report_email_list import (
    CANCELLED,
    FAILED,
    RELEASABLE,
    SENT,
    UNRELEASABLE,
    report_sends,
)
from parishkit.stewardship.reports.report_email_models import (
    ReportEmailPreparation,
    ReportEmailRecipient,
)

from .admin_cli_helpers.report_email import report_values
from .auth_builders import signed_in
from .campaign_builders import campaign_clock, complete_empty_catchup
from .family_mail_builders import claim as claim_mail
from .outbox_builders import change as change_outbox
from .report_builders import (
    DAILY_INSTANT,
    add_digest,
    begin,
    edit_report,
    execute,
    messages,
    prepare_due,
    produce,
    run_finalizers,
    set_user,
    settle_messages,
)
from .report_builders import WEEKLY_INSTANT as INSTANT
from .report_builders import allocated as daily_allocated
from .report_builders import weekly_allocated as allocated
from .response_builders import activate_response_service
from .task_logins import task_login
from .taskrun_builders import act
from .test_delivery_resolution_postgresql import failed_delivery, resolve
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_schedule_planning_postgresql import add_reminders
from .test_leader_emails_postgresql import (  # noqa: F401
    ORIGIN,
    mail_ready,
    prepared,
    production,
    recorded,
)
from .test_leader_emails_postgresql import schedule as schedule_leaders
from .test_outbox_postgresql import claim as claim_task
from .test_outbox_postgresql import submit
from .test_policy_postgresql import user
from .test_receipt_dispatch_postgresql import receipt
from .test_recipient_suppressions_postgresql import email
from .test_report_email_editor_postgresql import confirm, fields, post
from .test_report_email_send_now_postgresql import request as request_send_now
from .test_report_emails_page_postgresql import apply_requests, post_change, read
from .test_send_history_postgresql import PAGE as HISTORY
from .test_send_progress_postgresql import read_current, scope
from .test_sent_mail_postgresql import family_message, listed, notices, sent_mail
from .test_taskrun_postgresql import expire

pytestmark = pytest.mark.django_db(transaction=True)

# Sent mail's Delivery choices that list a stuck email, and those that do not.
FAILED_VIEWS = ("permanent_failure", "not_delivered")
WAITING_VIEWS = ("still_sending", "pending", "retry_wait")


def administrator():
    """The Administrator whom ``signed_in`` signed in."""
    return PortalUser.objects.get(email="admin@example.org")


def end_run(message_id, how="permanent_failure"):
    """End, or interrupt, the newest run of an email's delivery task.

    ``permanent_failure`` ends it for good. After ``retryable_failure`` the
    task tries again, and after ``lease_expired`` (its worker was lost)
    recovery does, both without a person.
    """
    message = OutboxMessage.objects.get(pk=message_id)
    newest = TaskRun.objects.filter(root_id=message.task_id).latest("retry_sequence")
    status = SimpleNamespace(task_id=newest.pk)
    if how == "lease_expired":
        return expire(claim_task(status, lease_seconds=1))
    return act(claim_task(status), how)


def shown(message_id):
    """The state an email reads as, by the rule's three spellings, which agree."""
    row = (
        OutboxMessage.objects.annotate(shown=shown_state())
        .values("state", "shown", "task_id")
        .get(pk=message_id)
    )
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {SHOWN_STATE_SQL.format(m='m')} "
            "FROM stewardship_outbox_message m WHERE m.id=%s",
            [message_id],
        )
        assert cursor.fetchone() == (row["shown"],)
    newest = (
        TaskRun.objects.filter(root_id=row["task_id"])
        .order_by("-retry_sequence")
        .values_list("state", flat=True)
        .first()
    )
    assert (row["shown"] == "stuck") is is_stuck(row["state"], newest)
    return row["shown"]


def detail(message_id):
    """The email's page read as the web login."""
    with task_login(ServiceRole.WEB, exact=True):
        return read_detail(message_id, QueryDict())


def in_views(message_id, views):
    """Which of Sent mail's Delivery choices list the email."""
    return {
        view for view in views if matching(state=view).filter(pk=message_id).exists()
    }


@pytest.mark.parametrize("how", ["retryable_failure", "lease_expired"])
def test_an_email_still_tried_by_itself_is_not_failed(response_service, how):
    """A task waiting to retry, or whose worker was lost, is tried again
    without a person, so its email stays Still sending everywhere."""
    harness = activate_response_service(response_service)
    message_id = family_message(harness)
    end_run(message_id, how)
    assert shown(message_id) == "pending"
    assert in_views(message_id, FAILED_VIEWS + ("needs_attention",)) == set()
    assert in_views(message_id, WAITING_VIEWS) == {"still_sending", "pending"}
    assert read_queue("production").total == 1
    data = detail(message_id)
    assert data["outcome"] == "still_sending" and data["choices"] == []


@pytest.mark.parametrize("kind", ["initial", "reminder", "receipt", "operational"])
def test_each_kind_of_email_reads_as_failed(response_service, kind):
    """A Family's invitation, reminder or confirmation needs attention; a
    notice is Failed too, but nobody can act on it."""
    harness = activate_response_service(response_service)
    if kind == "receipt":
        message_id = receipt(harness).pk
    elif kind == "operational":
        message_id = next(iter(notices(harness).values())).outbox_id
    else:
        message_id = family_message(harness, purpose=kind)
    assert shown(message_id) == "pending"
    end_run(message_id)
    assert shown(message_id) == "stuck"
    assert OutboxMessage.objects.get(pk=message_id).state == "pending"
    assert in_views(message_id, FAILED_VIEWS) == set(FAILED_VIEWS)
    assert in_views(message_id, WAITING_VIEWS) == set()
    actionable = kind != "operational"
    assert bool(in_views(message_id, ("needs_attention",))) is actionable
    assert in_views(message_id, ("needs_review",)) == set()
    data = detail(message_id)
    assert data["outcome"] == data["delivery"]["shown_state"] == "stuck"
    assert [row["choice"] for row in data["choices"]] == (
        ["try_again"] if actionable else []
    )


def test_a_ministry_leader_email_reads_as_failed(production):  # noqa: F811
    """On Sent mail and as the leader's Last emailed; it needs no attention,
    since its page never sends it again."""
    harness, _browser = production
    address = "leader-9@example.org"
    message_id = prepared(harness.service.store, [address])[address].outbox_id
    people = [{"email": address, "name": "Nine", "role": "ministry_leader"}]
    (row,) = leader_rows(people)
    assert str(row["emailed_label"]).startswith("Still sending")
    assert not row["emailed_failed"]
    end_run(message_id)
    assert shown(message_id) == "stuck"
    (row,) = leader_rows(people)
    assert str(row["emailed_label"]).startswith("Failed") and row["emailed_failed"]
    assert in_views(message_id, FAILED_VIEWS) == set(FAILED_VIEWS)
    assert in_views(message_id, ("needs_attention",)) == set()


def test_a_leader_email_whose_preparation_failed_reads_as_failed(
    production,  # noqa: F811
):
    """No email was made and nothing makes it any more (#3741): Last emailed
    says Failed, and still reads two queries. A preparation that is tried
    again by itself stays Still sending."""
    address = "leader-9@example.org"
    recorded([address])
    (identifier,) = schedule_leaders()
    people = [{"email": address, "name": "Nine", "role": "ministry_leader"}]

    def last_emailed():
        """The row's words and whether it failed, read as the web login."""
        with (
            task_login(ServiceRole.WEB, exact=True),
            CaptureQueriesContext(connection) as queries,
        ):
            (row,) = leader_rows(people)
        reads = [q for q in queries if q["sql"].startswith("SELECT")]
        assert len(reads) == 2
        return str(row["emailed_label"]), row["emailed_failed"]

    assert last_emailed() == ("Still sending (queued)", False)
    run = claim_task(SimpleNamespace(task_id=identifier))
    act(run, "permanent_failure")
    assert last_emailed() == ("Failed (before it was sent)", True)


def test_a_leader_email_made_before_the_preparation_failed_reads_as_failed(
    production,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """One of a request's two emails was made when its preparation failed for
    good (#3741). Neither goes out, so both leaders read Failed, and still do
    once mail dispatch cancelled the one that was made."""
    harness, _browser = production
    store = harness.service.store
    monkeypatch.setattr(operational_fanout, "BATCH_SIZE", 1)
    addresses = ["leader-9@example.org", "leader-4-9@example.org"]
    recorded(addresses)
    (identifier,) = schedule_leaders()
    owner = leader_owner(ORIGIN)
    with task_login(ServiceRole.WORKER, exact=True):
        execution = claim_hint(
            identifier,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={
                owner.task_type: operational_fanout.fanout_handler(store, owner=owner)
            },
        )
        with work_transaction():
            made = operational_fanout.prepare_page(execution.claim, store, owner)
    assert made == (1, 2)
    act(_status(TaskRun.objects.get(pk=identifier)), "permanent_failure")
    message = OutboxMessage.objects.get(purpose="leader_email")
    people = [
        {"email": one, "name": one, "role": "ministry_leader"} for one in addresses
    ]

    def outcomes():
        """Each leader's words and whether the row offers a new email."""
        with task_login(ServiceRole.WEB, exact=True):
            rows = leader_rows(people)
        return [(str(row["emailed_label"]), row["emailed_failed"]) for row in rows]

    failed = [("Failed (before it was sent)", True)] * 2
    assert message.state == "pending" and outcomes() == failed
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        assert execute_hint(
            message.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={
                "outbox_delivery": delivery_handler(
                    store, credential_path=tmp_path / "nonexistent-credential"
                )
            },
        )
    message.refresh_from_db()
    assert (message.state, message.reason) == ("cancelled", "preparation_failed")
    assert message.attempt == 0 and outcomes() == failed


def test_a_failed_email_is_not_work_to_come(family_mail):  # noqa: F811
    """Pause and resume mail and Dates and mail schedules count a stuck
    invitation as failed (#3741), read as the web login in one statement
    each, while the inventory and the work that previews bind stay as they
    were."""
    definition = ScheduleDefinition.objects.get()
    due = definition.current_revision.due_at
    with campaign_clock(due):
        message = prepare(family_mail)
        campaign_id = message.campaign_id

        def reads():
            """The bound inventory and work, and how each page shows them."""
            with (
                task_login(ServiceRole.WEB, exact=True),
                CaptureQueriesContext(connection) as queries,
            ):
                current, failed = read_inventory(campaign_id)
                work = shown_summary(campaign_id)
            assert len([q for q in queries if "stewardship_" in q["sql"]]) == 2
            assert current == inventory(campaign_id)
            bound = work_summary(campaign_id)
            assert fingerprint("domain", work) == fingerprint("domain", bound)
            return current, shown_inventory(current, failed), work[str(definition.pk)]

        current, page, work = reads()
        assert (current["queued"], page["queued"], page["failed"]) == (1, 1, 0)
        assert (work["cancellable"], work["stuck"]) == (1, 0)
        assert status("initial", due, work, due + timedelta(hours=1)) == "sending"

        end_run(message.pk)
        current, page, work = reads()
        assert (current["queued"], page["queued"], page["failed"]) == (1, 0, 1)
        kind = page["types"][message.purpose]
        assert (kind["queued"], kind["failed"]) == (0, 1)
        assert (work["cancellable"], work["stuck"]) == (1, 1)
        assert status("initial", due, work, due + timedelta(hours=1)) == "failed"


def test_every_place_shows_a_stuck_invitation_as_failed(
    family_mail,  # noqa: F811
    google,
):
    """Sent mail, the email's page, the Mail queue, the send's counts and
    history and the Family's Timeline, before and after its task failed; and
    Still sending again once an Administrator tries it again."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        _campaign, mode, _cycle = scope()
        browser, _ = signed_in()
        values = timelines.scope_values(
            SimpleNamespace(
                campaign_id=message.campaign_id,
                rehearsal_epoch_id=message.rehearsal_epoch_id,
                mode=mode,
            ),
            message.family_id,
        )

        def timeline_states():
            """The states the Family's Timeline reads."""
            with connection.cursor() as cursor:
                return [each.state for each in timelines.read_emails(cursor, values)]

        def history():
            """Family email history, as the web login serves it."""
            with task_login(ServiceRole.WEB, exact=True, reconnect=True):
                return browser.get(HISTORY).content.decode()

        counts = read_current()
        assert (counts.remaining, counts.failed, counts.stuck) == (1, 0, 0)
        assert read_queue(mode).total == 1 and timeline_states() == ["pending"]
        assert "In progress: watch it live" in history()

        end_run(message.pk)
        counts = read_current()
        assert (counts.remaining, counts.failed, counts.stuck) == (0, 1, 1)
        # Nothing is in progress, yet a stop still cancels the email.
        assert not counts.in_progress and counts.stoppable
        assert read_queue(mode).total == 0 and timeline_states() == ["stuck"]
        assert "In progress: watch it live" not in history()
        for state in ("needs_attention", "permanent_failure"):
            status, html = sent_mail(browser, state=state)
            assert status == 200 and listed(html, {message.pk})
            assert "Failed (before it was sent)" in html
            # Its box and Try again now say what to do here (#3916).
            assert 'data-select-row data-confirm-kind="retry_unsent"' in html
            assert "Open it to see what to do" not in html
        status, html = sent_mail(browser, state="still_sending")
        assert status == 200 and not listed(html, {message.pk})
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            own = browser.get(f"/admin/mail/sent/{message.pk}/").content.decode()
        assert "the automatic tries have ended" in own
        assert 'name="action" value="retry_unsent"' in own

        message.refresh_from_db()
        resolve(family_mail, administrator(), message, "retry_unsent")
        assert shown(message.pk) == "pending"
        counts = read_current()
        assert (counts.remaining, counts.failed, counts.stuck) == (1, 0, 0)
        assert read_queue(mode).total == 1


def test_a_later_reminder_does_not_hide_a_stuck_invitation(family_mail):  # noqa: F811
    """A reminder falls due after the invitation's email failed before it was
    sent, and is held behind it: the panel keeps the invitation, which can
    still be stopped (#3917), until its Family can't be emailed any more."""
    harness, actor = family_mail, uuid4()
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        end_run(message.pk)
    rows = add_reminders(harness.service.store, harness.campaign, actor)
    first = ScheduleDefinition.objects.get(pk=UUID(rows[0]["id"]))
    with campaign_clock(first.current_revision.due_at):
        with scheduler_session() as guard:
            plan_family(guard, family_id=message.family_id, worker_id=actor)
        assert ScheduleOccurrence.objects.filter(definition=first).exists()
        counts = read_current()
        assert (counts.kind, counts.stuck, counts.stoppable) == ("initial", 1, True)
        FamilyCampaign.objects.filter(pk=message.family_id).update(
            email_deliverable=False, version=F("version") + 1
        )
        assert read_current().kind == "reminder"


def test_a_stuck_retry_is_not_waiting_to_retry(family_mail):  # noqa: F811
    """A temporary refusal whose task then failed: System health's Waiting to
    retry and a halt's waiting count leave it out."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = failed_delivery(family_mail, Status.TRANSIENT)
        assert message.state == "retry_wait" and shown(message.pk) == "stuck"
        assert in_views(message.pk, WAITING_VIEWS) == set()
        assert system_health._retries(message.mode) == (0, 0, None)
        assert mail_halt_clear._waiting() == 0


def test_a_users_timeline_reads_the_state_shown(response_service, google):
    """The emails meant for an address, on that user's Timeline."""
    harness = activate_response_service(response_service)
    signed_in()
    admin = PortalUser.objects.get(email="admin@example.org").pk
    message_id = family_message(harness)
    for expected in ("pending", "stuck"):
        with task_login(ServiceRole.WEB, exact=True):
            (row,) = read_emails("second@example.org", admin)
        assert (row["id"], row["state"]) == (message_id, expected)
        if expected == "pending":
            end_run(message_id)


def test_a_stuck_email_waits_for_a_person_not_for_another(live_response_service):
    """What a waiting email waits for (test_mail_waits_postgresql) is not said
    of one that nothing sends without a person."""
    harness = live_response_service
    message = receipt(harness, production=True)
    change_outbox(submit(email(harness)), DeliveryAction.MARK_UNKNOWN)
    assert detail(message.pk)["wait"]["reason"] == "unsettled"
    end_run(message.pk)
    assert detail(message.pk)["wait"] is None


def test_reading_the_rule_adds_no_query(response_service, google):
    """Sent mail and the Mail queue run as many queries with stuck emails as
    with waiting ones, however many there are."""
    harness = activate_response_service(response_service)
    signed_in()
    admin = PortalUser.objects.get(email="admin@example.org").pk
    ids = [family_message(harness) for _ in range(3)]

    def cost():
        """The statements of Sent mail's list, by filter, and the queue's."""
        found = []
        for state in ("all", "needs_attention", "permanent_failure"):
            with (
                task_login(ServiceRole.WEB, exact=True),
                CaptureQueriesContext(connection) as queries,
            ):
                read_listing(QueryDict(f"state={state}"), actor=admin)
            found.append(len(queries))
        with CaptureQueriesContext(connection) as queries:
            read_queue("production")
        assert len(queries) == 1
        return found

    before = cost()
    end_run(ids[0])
    assert cost()[0] == before[0]
    one = cost()
    for message_id in ids[1:]:
        end_run(message_id)
    assert cost() == one


def stuck_report(harness):
    """A due report send whose every email failed before it was sent: the
    report's id and those emails' ids."""
    preparation = allocated(harness)
    ids = list(messages().values_list("pk", flat=True))
    assert ids and open_send(preparation.definition_id, preparation.mode) == IN_FLIGHT
    for message_id in ids:
        end_run(message_id)
    with CaptureQueriesContext(connection) as queries:
        found = open_send(preparation.definition_id, preparation.mode)
    assert found == RELEASABLE and len(queries) == 2
    return preparation.definition_id, ids


def test_report_emails_shows_the_send_as_failed(live_response_service, google):
    """The report needs attention, with Edit and Delete offered; Send now and
    Pause are off on the page and refused by the server."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier, ids = stuck_report(harness)
        admin, _ = signed_in()
        html = read(admin).content.decode()
        assert 'data-report-status="attention"' in html
        assert "choose Try again now on its Sent mail page first" in html
        assert 'data-confirm-open="report-delete-dialog"' in html
        for dialog in ("send-now", "pause"):
            assert f'data-confirm-open="report-{dialog}-dialog"' not in html
        assert post_change(admin, "pause", identifier).status_code == 403
        assert apply_requests(harness.service.store) == []
        with pytest.raises(DatabaseError, match="no open send"):
            request_send_now(harness, administrator(), uuid4())
        assert {shown(each) for each in ids} == {"stuck"}


def test_deleting_the_report_cancels_its_stuck_emails(live_response_service, google):
    """Nothing is left that a later Try again could send, or without an
    owner: a cancelled email is final."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier, ids = stuck_report(harness)
        admin, _ = signed_in()
        assert post_change(admin, "delete", identifier).status_code == 302
        assert len(apply_requests(harness.service.store)) == 1
        assert report_values(identifier) is None
        assert {shown(each) for each in ids} == {"cancelled"}
        assert prepare_due() == []
        assert set(messages().values_list("pk", flat=True)) == set(ids)


def attempt(message_id, status):
    """Hand a report's email to the mail service, which answers ``status``;
    unless it took the email, the delivery task then fails for good."""
    message = OutboxMessage.objects.get(pk=message_id)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim_mail(message)
        assert begin(message, execution) is not None
        finish_submission(message.pk, execution.claim, FamilyDeliveryResult(status, 1))
    if status != Status.ACCEPTED:
        run = TaskRun.objects.get(pk=message.task_id)
        act(_status(run), "permanent_failure")


def results(identifier):
    """Each send's result, newest first, as the web login reads Past sends."""
    preparation = ReportEmailPreparation.objects.filter(definition_id=identifier)
    first = preparation.first()
    with task_login(ServiceRole.WEB, exact=True):
        sends = report_sends(first.campaign_id, first.mode, [str(identifier)])
    return [send["result"] for send in sends[str(identifier)]]


def opened(identifier):
    """What the report's open sends hold a change for."""
    preparation = ReportEmailPreparation.objects.filter(definition_id=identifier)
    return open_send(identifier, preparation.first().mode)


def test_a_refused_email_may_be_released(live_response_service):
    """The mail service refused the email, so it never had it, however often
    it was tried."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier = allocated(harness).definition_id
        (message_id,) = messages().values_list("pk", flat=True)
        attempt(message_id, Status.TRANSIENT)
        assert shown(message_id) == "stuck"
        assert opened(identifier) == RELEASABLE
        # Tried again: still going, then stuck again, and still never had.
        message = OutboxMessage.objects.get(pk=message_id)
        keys = dict(general=None, public=None)
        principal = user("admin@example.org")
        resolve(harness, principal, message, "retry_unsent", **keys)
        assert opened(identifier) == IN_FLIGHT
        end_run(message_id)
        assert opened(identifier) == RELEASABLE


def test_an_email_once_uncertain_holds_every_change(live_response_service, google):
    """A resend that fails before it is sent leaves the first try in doubt."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier = allocated(harness).definition_id
        (message_id,) = messages().values_list("pk", flat=True)
        attempt(message_id, Status.UNKNOWN)
        assert opened(identifier) == IN_FLIGHT
        admin, _ = signed_in()
        message = OutboxMessage.objects.get(pk=message_id)
        keys = dict(general=None, public=None)
        resolve(harness, administrator(), message, "resend", **keys)
        end_run(message_id)
        assert shown(message_id) == "stuck"
        assert opened(identifier) == UNRELEASABLE
        html = read(admin).content.decode()
        assert 'data-report-status="attention"' in html
        assert 'data-confirm-open="report-delete-dialog"' not in html
        assert post_change(admin, "delete", identifier).status_code == 403
        assert shown(message_id) == "stuck"


def test_a_stuck_send_behind_a_newer_one_still_needs_attention(
    live_response_service, google
):
    """The page counts every send of the report, as the server does."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier = daily_allocated(harness).definition_id
        ids = list(messages().values_list("pk", flat=True))
        for message_id in ids:
            end_run(message_id)
    with campaign_clock(INSTANT + timedelta(days=1)):
        prepare_due()
        newer = list(messages().exclude(pk__in=ids))
        assert newer
        for message in newer:
            attempt(message.pk, Status.ACCEPTED)
        assert {shown(each) for each in ids} == {"stuck"}
        assert results(identifier)[0] == SENT
        admin, _ = signed_in()
        html = read(admin).content.decode()
        assert 'data-report-status="attention"' in html
        assert "An email of one of its sends failed" in html
        assert 'data-confirm-open="report-send-now-dialog"' not in html
        assert 'data-confirm-open="report-delete-dialog"' in html


def test_an_edited_stuck_send_now_is_not_made_again(live_response_service):
    """A Send now is in no schedule: its email is cancelled and that is all."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier = allocated(harness).definition_id
        settle_messages()
        execute(request_send_now(harness, user("admin@example.org"), uuid4()))
        message_id = messages().get(state="pending").pk
        end_run(message_id)
        assert opened(identifier) == RELEASABLE
        before = messages().count()
        edit_report(harness.service.store, identifier, name="Renamed report")
        assert shown(message_id) == "cancelled"
        assert prepare_due() == [] and messages().count() == before
        assert results(identifier) == [CANCELLED, SENT]


def test_an_edit_resends_only_to_those_who_did_not_get_it(live_response_service):
    """One of two recipients had the email: the send made again, with the new
    subject and name, goes to the other alone."""
    harness = live_response_service
    store = harness.service.store
    report = add_digest(store, harness.campaign, weekly=True)
    set_user(store, "second@example.org", "administrator")
    with campaign_clock(INSTANT):
        identifier = allocated(harness, identifier=report).definition_id
        rows = ReportEmailRecipient.objects.filter(outbox_id__isnull=False)
        delivered, failed = rows.order_by("address")
        attempt(delivered.outbox_id, Status.ACCEPTED)
        end_run(failed.outbox_id)
        assert results(identifier) == [FAILED]
        edit_report(store, identifier, name="Renamed", subject="New subject")
        # The first send reached somebody, so it stays Sent.
        assert results(identifier) == [SENT]
        prepare_due()
        fresh = rows.exclude(pk__in=[delivered.pk, failed.pk]).get()
        assert fresh.address == failed.address
        assert "New subject" in fresh.snapshot.subject
        assert fresh.snapshot.values["name"] == "Renamed"
        revision = ScheduleDefinition.objects.get(pk=identifier).current_revision_id
        assert fresh.snapshot.preparation.revision_id == revision
        assert shown(delivered.outbox_id) == "delivered"
        assert shown(failed.outbox_id) == "cancelled"
        assert prepare_due() == []


def test_try_again_is_refused_until_a_change_is_applied(live_response_service, google):
    """Between Apply and the change taking effect, which deletes the report and so
    cancels the email, nothing may set it going; the refusal says why (#4137)."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier, ids = stuck_report(harness)
        admin, _ = signed_in()
        assert post_change(admin, "delete", identifier).status_code == 302
        message = OutboxMessage.objects.get(pk=ids[0])
        keys = dict(general=None, public=None)
        with pytest.raises(RecipientLeaving, match="or deletes the report, is waiting"):
            resolve(harness, administrator(), message, "retry_unsent", **keys)
        assert shown(ids[0]) == "stuck"
        assert len(apply_requests(harness.service.store)) == 1
        assert {shown(each) for each in ids} == {"cancelled"}
        assert results(identifier) == [CANCELLED]


def test_a_refused_send_waits_for_resume_and_goes_to_who_missed_it(
    live_response_service, google, monkeypatch
):
    """The fault of #3779: one recipient's address refused a send for good, a
    later send went out, and the row offers Pause. Pause sends nothing; Resume
    says that it sends, on its own form, and only that recipient gets it."""
    harness = live_response_service
    store = harness.service.store
    clock = {"now": DAILY_INSTANT}
    for module, name, value in (
        (report_email_views, "timezone", SimpleNamespace(now=lambda: clock["now"])),
        (report_email_changes, "database_now", lambda: clock["now"]),
    ):
        monkeypatch.setattr(module, name, value)
    with campaign_clock(clock["now"]):
        identifier = add_digest(store, harness.campaign)
        set_user(store, "second@example.org", "administrator", name="Second")
        harness.campaign.refresh_from_db()
        complete_empty_catchup(harness.campaign, uuid4())
        prepare_due()
        got, missed = messages().values_list("pk", flat=True)
        attempt(got, Status.ACCEPTED)
        attempt(missed, Status.PERMANENT)
    clock["now"] += timedelta(days=1)
    with campaign_clock(clock["now"]):
        assert len(prepare_due()) == 1
        settle_messages()
        run_finalizers()
        admin, _ = signed_in()
        html = read(admin).content.decode()
        assert 'data-confirm-open="report-pause-dialog"' in html
        assert post_change(admin, "pause", identifier).status_code == 302
        apply_requests(store)
        assert not produce()
    clock["now"] += timedelta(hours=2)
    with campaign_clock(clock["now"]):
        assert not produce()
        html = read(admin).content.decode()
        assert 'data-confirm-open="report-resume-send-dialog"' in html
        assert 'data-confirm-open="report-resume-dialog"' not in html
        sent = set(messages().values_list("pk", flat=True))
        # A list read earlier, which said nothing of it, that it waits, or
        # that only the Testing recipient gets it, sends nothing.
        for said in ({}, {"mode": "production"}, {"mode": "testing", "sends": "now"}):
            assert post_change(admin, "resume", identifier, **said).status_code == 409
        assert apply_requests(store) == [] and not produce()
        said = {"mode": "production", "sends": "now"}
        assert post_change(admin, "resume", identifier, **said).status_code == 302
        apply_requests(store)
        assert len(prepare_due()) == 1
        (fresh,) = messages().exclude(pk__in=sent)
        address = ReportEmailRecipient.objects.values_list("address", flat=True)
        assert address.get(outbox_id=fresh.pk) == address.get(outbox_id=missed)
        settle_messages()
        run_finalizers()
        assert prepare_due() == []


def test_an_edit_replaces_the_stuck_emails(live_response_service, google):
    """The editor says what applying does, and Apply cancels the emails."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier, ids = stuck_report(harness)
        admin, _ = signed_in()
        path = reverse("admin:report_email_edit", args=[identifier])
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = admin.get(path)
        assert b"Applying a change here cancels that email" in page.content
        saved = report_values(identifier)
        answer = post(
            admin,
            path,
            fields(
                name=saved["name"],
                sends="repeat",
                editor_mode="advanced",
                frequency="weekly",
                weekdays=["2", "4"],
                from_kind="campaign_start",
                until_kind="campaign_end",
                time="10:30",
                recipient=["group:administrators"],
                block=["additional_information"],
            ),
        )
        assert answer.status_code == 200, answer.content
        # The review, and the words that follow Apply, say that the send is
        # made again by itself.
        assert answer.content.count(b"sent again at once") == 2
        assert confirm(admin, path, answer).status_code == 302
        apply_requests(harness.service.store)
        assert {shown(each) for each in ids} == {"cancelled"}


def test_an_owed_send_is_made_once_with_the_new_content(live_response_service):
    """After an edit the missed send is made again, once for each recipient;
    the emails with the old content stay cancelled."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier, ids = stuck_report(harness)
        edit_report(harness.service.store, identifier, name="Renamed report")
        assert {shown(each) for each in ids} == {"cancelled"}
        prepare_due()
        fresh = messages().exclude(pk__in=ids)
        assert set(fresh.values_list("state", flat=True)) == {"pending"}
        assert fresh.count() == len(ids)
        assert {shown(each) for each in ids} == {"cancelled"}


def test_a_try_again_between_review_and_apply_refuses_the_delete(
    live_response_service, google
):
    """The review is bound to the report's work, so an email that an
    Administrator set going again is not cancelled under it."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        identifier, ids = stuck_report(harness)
        admin, _ = signed_in()
        path = reverse("admin:report_email_edit", args=[identifier])
        answer = post(admin, path, {"action": "delete_preview"})
        assert answer.status_code == 200, answer.content
        resolve(
            harness,
            administrator(),
            OutboxMessage.objects.get(pk=ids[0]),
            "retry_unsent",
            general=None,
            public=None,
        )
        assert confirm(admin, path, answer).status_code == 409
        apply_requests(harness.service.store)
        assert report_values(identifier) is not None
        assert shown(ids[0]) == "pending"
