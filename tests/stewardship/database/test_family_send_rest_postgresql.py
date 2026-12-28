"""Send to the rest (#2546): a stopped send's skipped Families, emailed.

Each test stops a Family send as Stop this send's tests do (#531), then
previews and confirms Send to the rest through the Mail queue page or
``pk-admin``. Confirming records a schedule change; the configuration
installer applies it as a new revision, a new and unstopped send, which
the real restricted logins plan and send to the synthetic Families with a
fake provider. The Families the stopped send reached are never emailed
again. See the background-processing spec, "Sending a stopped send to the
rest", and the admin-portal spec, "Send to the rest", for the words.
"""

import re
from datetime import timedelta
from threading import Barrier, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection, connections
from django.urls import reverse
from django.utils.html import escape

from parishkit.stewardship.accounts import change_waits, configuration_models
from parishkit.stewardship.accounts import family_send_rest_commands as rests
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.configuration_requests import record_request
from parishkit.stewardship.accounts.content_forms import revision_patch
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import family_mail_delivery_tasks, send_rest_offer
from parishkit.stewardship.jobs.family_mail_models import FamilyMailPreparation
from parishkit.stewardship.jobs.family_mail_tasks import TASK_TYPE as PREPARE
from parishkit.stewardship.jobs.family_mail_tasks import retry_preparation
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.send_progress import read_send
from parishkit.stewardship.jobs.storage import _status

from . import response_builders
from .auth_builders import auth_service, google, signed_in, unguarded  # noqa: F401
from .automation_builders import paired
from .campaign_builders import campaign_clock
from .role_grants import web_login
from .task_logins import task_login
from .taskrun_builders import act
from .test_delivery_resolution_postgresql import resolve
from .test_family_mail_bulk_postgresql import (
    EXTRA,
    Provider,
    _one_batch,
    families,  # noqa: F401
    plan,
    prepare_all,
    prepare_owner,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import (
    claim,
    family_mail,  # noqa: F401
)
from .test_family_mail_prepare_ahead_postgresql import add_reminder
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import (
    production,
    retry_now,
    stop,
    stop_as_admin,
)
from .test_outbox_boundaries_postgresql import control
from .test_response_submission_postgresql import form_and_answers
from .test_response_submission_postgresql import submit as submit_response

pytestmark = pytest.mark.django_db(transaction=True)

PAGE = "/admin/mail/queue/"
OFFER = 'value="rest_preview"'
REQUESTED = "family_send_rest_requested"
# The offer line's button (absent while Send to the rest is being applied).
BUTTON = 'id="send-rest-button"'
# The preview's paused line, the same in Testing and Production (#2558).
PAUSED_LINE = "Mail is paused, so these emails wait until it resumes."


def offer_state(page):
    """The offer line's state on a Mail queue page, or None without one."""
    found = re.search(r'data-rest-offer="([a-z]+)"', page)
    return found and found[1]


def requested():
    """The schedule changes Send to the rest recorded (the fixture's own
    setup recorded other configuration requests)."""
    return ConfigurationChangeRequest.objects.filter(
        pk__in=AuditEvent.objects.filter(event_type=REQUESTED).values("subject_id")
    )


def schedule(kind="initial"):
    """The first schedule of ``kind``, with its current revision."""
    return (
        ScheduleDefinition.objects.select_related("current_revision")
        .filter(kind=kind)
        .order_by("current_revision__due_at")
        .first()
    )


def invitation():
    """The invitation schedule, with its current revision."""
    return schedule("initial")


def post(client, **fields):
    """Post one step to the Mail queue page, as its forms do."""
    return client.post(
        PAGE, {"csrfmiddlewaretoken": client.cookies["pk_admin_csrf"].value, **fields}
    )


def token_of(response):
    """The preview's signed binding, from its confirm form."""
    return token_of_body(response.content.decode())


def token_of_body(body):
    """The preview's signed binding, from a page's text."""
    return re.search(r'name="token" value="([^"]+)"', body)[1]


def emails_of(definition, since=None):
    """The emails of ``definition``'s current revision: an invitation's by
    its occurrences, a reminder's by purpose (made after ``since``)."""
    if definition.kind == "reminder":
        emails = OutboxMessage.objects.filter(purpose="reminder")
        return emails if since is None else emails.filter(created_at__gt=since)
    return OutboxMessage.objects.filter(
        semantic_key__in=ScheduleOccurrence.objects.filter(
            revision_id=definition.current_revision_id
        ).values("pk")
    )


# Rows the database stamped with its own (real) clock before the campaign
# clock's 2054: the tests shift only the campaign clock.
_UNSTAMPED = "2050-01-01T00:00:00+00:00"


def stamp_deliveries(instant):
    """Record every fulfillment not yet stamped as made at ``instant``.

    A Family's invitation is "delivered before" a stopped reminder's time
    by its fulfillment's ``created_at`` (#2563), which the database writes
    from its real clock, while these tests move only the campaign clock.
    So after each send at a campaign time, its new fulfillments are given
    that time, as Production would record them.
    """
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_schedule_fulfillment SET created_at=%s "
            "WHERE created_at<%s",
            [instant, _UNSTAMPED],
        )


def made_at(definition, instant):
    """Record ``definition``'s current revision as made at ``instant`` on
    the campaign clock, as Production would (see ``stamp_deliveries``): a
    revision due at or before that time is a resend due at once (#2563)."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_schedule_revision SET created_at=%s "
            "WHERE id=(SELECT current_revision_id "
            "FROM stewardship_schedule_definition WHERE id=%s)",
            [instant, definition.pk],
        )


def stopped_after_first(harness, path, monkeypatch, provider=None, definition=None):
    """Send ``definition`` (the invitation by default) until its first email
    lands, then stop it.

    The rest of its batch is held definitely unsent, then cancelled as
    stopped once each hold is due, so nothing of the stopped send is still
    going out (a provider answering ``Status.UNKNOWN`` leaves that first
    email not sure it arrived). Returns the provider, the Family it reached
    and the time the stopped send settled (an hour after it fell due).
    """
    _one_batch(monkeypatch)
    provider = provider or Provider()
    definition = definition or invitation()
    first = len(provider.calls) + 1

    def stop_after_first(count):
        """Stop the send as soon as its first message is sent."""
        if count == first:
            stop_as_admin(harness.campaign, definition=definition)

    provider.on_call = stop_after_first
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    start = definition.current_revision.due_at
    with campaign_clock(start):
        send_everything(harness, path)
    mine = emails_of(definition)
    held = list(mine.exclude(state__in=("delivered", "delivery_unknown")))
    retry_now(held)
    later = start + timedelta(hours=1)
    with campaign_clock(later):
        for message in held:
            single(harness, path, message.task_id)
    provider.on_call = None
    reached = mine.get(state__in=("delivered", "delivery_unknown")).family_id
    stamp_deliveries(start)
    return provider, reached, later


# A Testing Family code (``cryptography.new_code``: "I" and seven letters)
# and a Family link's token.
_REAL_CODE = re.compile(r"\bI[ABCDEFGHJKMNPQRSTUVWXYZ]{7}\b")
_REAL_LINK = re.compile(r"/access/(?!sample-household-link)|test\.[A-Za-z0-9_-]{16}")


def assert_sample_names_no_family(sample):
    """See the email's sample names no Family of the fixture: none of the
    emailed Families' names (Household0, Head0, …) or anyone's address,
    and no Family code or link but the sample's. The corpus's plain words
    (Example, Member) may be ordinary words of an email, so a name is
    checked only where the fixture made it distinct (a digit) or it is an
    address."""
    data = response_builders.response_source()
    for record in (*data.families.values(), *data.members.values()):
        for field in ("lastName", "firstName", "eMailAddress", "emailAddress"):
            value = (record.get(field) or "").strip()
            if any(ch.isdigit() for ch in value) or "@" in value:
                assert value not in sample, value
    assert not _REAL_CODE.search(sample) and not _REAL_LINK.search(sample)


class NoSender:
    """An applied email integration without its sender or reply-to."""

    class objects:
        """Its manager: every filter finds the bare integration."""

        @staticmethod
        def filter(**_):
            """One integration with no settings."""
            return SimpleNamespace(first=lambda: SimpleNamespace(settings={}))


def install(harness, request_id):
    """Apply a recorded configuration request, as the installer would."""
    return install_request(
        harness.service.store, request_id=request_id, correlation_id=uuid4()
    )


def prepare_each(harness):
    """Run the worker's bulk preparation once per preparation task not yet
    done (``prepare_all`` hints only one, and a reminder's batch is its own
    task)."""
    owner = prepare_owner(harness)
    tasks = TaskRun.objects.filter(task_type=PREPARE).exclude(state="succeeded")
    for task in list(tasks.values_list("pk", flat=True)):
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            owner.bulk(task)
        connections.close_all()


def send_everything(harness, path):
    """Plan, prepare and send all that is due now."""
    plan()
    prepare_all(harness)
    prepare_each(harness)
    send_all(harness, path)


def test_the_mail_queue_sends_a_stopped_send_to_the_rest_in_place(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The offer, the preview with its context, count and sample, Keep it
    stopped, the confirm button that names what it does, the outcome that
    says it is recorded, the event, the offer while it is applied, a
    replay, and then the new send: only the Families the stop skipped are
    emailed, in Testing only to the Testing recipient, and the new send can
    itself be stopped."""
    harness, path = families
    admin, _ = signed_in()
    provider, reached, later = stopped_after_first(harness, path, monkeypatch)
    stopped = invitation()
    with campaign_clock(later):
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "ready"
        assert f"{EXTRA} Families not reached." in page
        assert 'value="stop_preview"' not in page
        preview = post(admin, action="rest_preview")
        assert preview.status_code == 200
        body = preview.content.decode()
        assert "data-rest-preview" in body
        assert "1 Family got it before the stop." in body
        assert f"Families who get it: {EXTRA}." in body
        assert "Dates and mail schedules will show this email at" in body
        assert escape(str(rests.NOT_AGAIN)) in body
        assert escape(str(rests.REMINDERS_SKIPPED)) in body
        assert "Testing mode: these emails go only to the Testing recipient." in body
        # Not paused, so no paused line (#2558).
        assert PAUSED_LINE not in body
        # Testing's button says what happens there.
        assert f"Send {EXTRA} test emails</button>" in body
        assert f"Nothing is sent until you choose Send {EXTRA} test emails." in body
        # See the email: the real renderer's TEST banner, the sample's
        # made-up code and no link address.
        sample = body.split("data-rest-sample>")[1].split("</details>")[0]
        assert "TEST" in sample and "ABCDEFGH" in sample
        assert "href=" not in sample
        assert "PARISHKIT_REDACTED" not in sample
        # No real Family of the fixture: no name, address, code or link.
        assert_sample_names_no_family(sample)
        # An email integration without a sender leaves the sample out.
        with monkeypatch.context() as patch:
            patch.setattr(configuration_models, "AppliedIntegration", NoSender)
            bare = post(admin, action="rest_preview")
        assert bare.status_code == 200
        assert "data-rest-sample" not in bare.content.decode()
        assert token_of(bare)
        token = token_of(preview)
        value = rests.binding(token)
        assert value["families"] == EXTRA
        assert value["revision"] == str(stopped.current_revision_id)
        # Keep it stopped closes the preview and changes nothing.
        kept = post(admin, action="rest_cancel")
        assert kept.status_code == 200
        assert "data-rest-preview" not in kept.content.decode()
        assert offer_state(kept.content.decode()) == "ready"
        assert not requested().exists()
        done = post(admin, action="rest_confirm", token=token)
        assert done.status_code == 200, done.content.decode()
        body = done.content.decode()
        assert "Send to the rest recorded</h2>" in body
        assert (
            f"Send to the rest recorded for {EXTRA} Families. Its emails start "
            "once the change is applied." in body
        )
        assert "once mail resumes" not in body
        request = requested().get()
        assert f"/admin/changes/{request.pk}" in body
        assert request.patch[0]["section"] == "schedules"
        assert request.patch[0]["id"] == str(stopped.pk)
        event = AuditEvent.objects.get(event_type=REQUESTED)
        assert (
            event.subject_id == request.pk
            and event.auditcontext.context["count"] == EXTRA
        )
        # While the change waits for the installer the line says so, with
        # no button, and a replay of the same confirmation returns the same
        # request.
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "pending" and BUTTON not in page
        assert "Send to the rest is being applied" in page
        assert f"/admin/changes/{request.pk}" in page
        refused = post(admin, action="rest_preview")
        assert refused.status_code == 409
        assert escape(str(rests.ALREADY_APPLYING)) in refused.content.decode()
        again = post(admin, action="rest_confirm", token=token)
        assert again.status_code == 200 and "data-rest-done" in again.content.decode()
        assert f"recorded for {EXTRA} Families" in again.content.decode()
        assert requested().count() == 1
        assert AuditEvent.objects.filter(event_type=REQUESTED).count() == 1
        assert install(harness, request.pk).state == "applied"
    # Confirming sends nothing by itself: the new send is ordinary work.
    assert len(provider.calls) == 1
    renewed = invitation()
    assert renewed.current_revision_id != stopped.current_revision_id
    # An invitation keeps its time, one minute earlier (#2563).
    assert renewed.current_revision.due_at == (
        stopped.current_revision.due_at - timedelta(minutes=1)
    )
    with campaign_clock(later + timedelta(minutes=1)):
        counts = read_send(harness.campaign.pk, "testing", 0, _now())
        assert counts.stopped_at is None and counts.stoppable
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) is None and 'value="stop_preview"' in page
        assert "data-rest-slot" in page
        send_everything(harness, path)
    again = emails_of(renewed)
    assert again.count() == EXTRA
    assert {message.state for message in again} == {"delivered"}
    assert reached not in {message.family_id for message in again}
    assert len(provider.calls) == 1 + EXTRA
    assert set(provider.calls) == {("test@example.org",)}


def fail_preparations(tickets):
    """Fail each preparation for good, so its email is never made."""
    for ticket in tickets:
        queued = _status(TaskRun.objects.get(pk=ticket.task_id))
        failed = act(act(queued, "claim"), "permanent_failure")
        assert failed.state == "failed"


def retry_as_admin(harness, ticket):
    """An Administrator's Retry of a failed preparation in Background work."""
    admin = PortalUser.objects.get(email="admin@example.org")
    with web_login():
        return retry_preparation(
            harness.service.store, admin.pk, ticket.pk, command_id=uuid4()
        )


def stop_on_page(admin):
    """Stop the panel's send as the page does; the counts it recorded."""
    preview = post(admin, action="stop_preview")
    assert preview.status_code == 200, preview.content.decode()
    done = post(admin, action="stop_confirm", token=token_of(preview))
    assert done.status_code == 200 and "data-stop-done" in done.content.decode()
    return FamilySendStop.objects.latest("created_at").impact


def rest_on_page(harness, admin):
    """Send to the rest as the page does, applied; its count of Families."""
    preview = post(admin, action="rest_preview")
    assert preview.status_code == 200, preview.content.decode()
    token = token_of(preview)
    assert post(admin, action="rest_confirm", token=token).status_code == 200
    assert install(harness, requested().latest("created_at").pk).state == "applied"
    return rests.binding(token)["families"]


@pytest.mark.parametrize("mode", ["testing", "production"])
def test_a_send_that_could_not_be_prepared_is_stopped_and_sent_to_the_rest(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    mode,
):
    """Every preparation failed, so no email exists (#3917): the send is
    over, but the page still stops it, and Send to the rest then emails
    every Family once. After the stop a Retry is refused. The new send's
    preparations fail too: it is due a minute before the stopped one, yet
    the page shows it and stops it as well, and the next one goes out."""
    harness, path = families
    if mode == "production":
        harness = production(harness)
    admin, _ = signed_in()
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    start = invitation().current_revision.due_at
    with campaign_clock(start):
        plan()
        tickets = list(FamilyMailPreparation.objects.all())
        assert len(tickets) == EXTRA + 1
        fail_preparations(tickets)
        page = admin.get(PAGE).content.decode()
        assert "No Family email send is in progress right now" in page
        assert f"0 sent, {EXTRA + 1} failed" in page
        assert f"{EXTRA + 1} emails failed before they were sent." in page
        assert 'value="stop_preview"' in page and offer_state(page) is None
        assert stop_on_page(admin) == {
            "skipped": EXTRA + 1,
            "cancelled": 0,
            "sending": 0,
            "unknown": 0,
            "busy": 0,
            "unreached": 0,
        }
        assert set(ScheduleOccurrence.objects.values_list("state", "reason")) == {
            ("skipped", "send_stopped")
        }
        with pytest.raises(PermissionError):
            retry_as_admin(harness, tickets[0])
        page = admin.get(PAGE).content.decode()
        assert 'value="stop_preview"' not in page and offer_state(page) == "ready"
        assert f"{EXTRA + 1} Families not reached." in page
        assert rest_on_page(harness, admin) == EXTRA + 1
    with campaign_clock(start + timedelta(minutes=1)):
        plan()
        second = invitation().current_revision_id
        fail_preparations(
            FamilyMailPreparation.objects.filter(
                occurrence_id__in=ScheduleOccurrence.objects.filter(
                    revision_id=second
                ).values("pk")
            )
        )
        cycle = harness.campaign.production_cycle if mode == "production" else 0
        counts = read_send(harness.campaign.pk, mode, cycle, _now())
        assert (counts.revision_id, counts.prepare_failed) == (second, EXTRA + 1)
        page = admin.get(PAGE).content.decode()
        assert 'value="stop_preview"' in page and offer_state(page) is None
        assert stop_on_page(admin)["skipped"] == EXTRA + 1
        assert rest_on_page(harness, admin) == EXTRA + 1
    with campaign_clock(start + timedelta(minutes=2)):
        send_everything(harness, path)
        send_everything(harness, path)
    sent = emails_of(invitation())
    assert {message.state for message in sent} == {"delivered"}
    assert len({message.family_id for message in sent}) == EXTRA + 1
    # No email but these was ever made, and each went out once.
    assert OutboxMessage.objects.count() == sent.count() == EXTRA + 1
    assert len(provider.calls) == EXTRA + 1
    assert (set(provider.calls) == {("test@example.org",)}) is (mode == "testing")


def test_only_families_without_the_email_or_an_answer_are_sent_the_rest(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """One Family got the email, one answered, and the other preparations
    failed (#3917). Of two retried when the stop is confirmed, the stop
    cancels the queued one and the running one makes no email. The rest goes
    once to each Family that has neither the email nor an answer."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    start = invitation().current_revision.due_at
    owner = prepare_owner(harness, None)
    with campaign_clock(start):
        plan()
        # The fixture's signed-in Family, which answers below.
        answered = FamilyCampaign.objects.get(
            campaign=harness.campaign, family_duid=1
        ).pk
        others = FamilyMailPreparation.objects.exclude(
            occurrence_id=ScheduleOccurrence.objects.get(target=f"family:{answered}").pk
        )
        first, queued, running, *_ = others.order_by("pk")
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            owner.execute(claim(first, owner))
        connections.close_all()
        send_all(harness, path)
        got = OutboxMessage.objects.get(state="delivered").family_id
        fail_preparations(FamilyMailPreparation.objects.exclude(pk=first.pk))
        form, answers = form_and_answers(harness)
        assert submit_response(harness, form, answers).submission is not None
        retried = retry_as_admin(harness, queued)
        again = SimpleNamespace(task_id=retry_as_admin(harness, running).run_id)
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            execution = claim(again, owner)
        connections.close_all()
        assert stop_on_page(admin)["skipped"] == EXTRA
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            owner.execute(execution)
        connections.close_all()
        for run in (retried.run_id, again.task_id):
            assert TaskRun.objects.get(pk=run).state == "cancelled"
        assert emails_of(invitation()).count() == 1
        assert rest_on_page(harness, admin) == EXTRA - 1
    with campaign_clock(start + timedelta(minutes=1)):
        send_everything(harness, path)
        send_everything(harness, path)
    sent = emails_of(invitation())
    assert {message.state for message in sent} == {"delivered"}
    reached = [message.family_id for message in sent]
    assert len(reached) == len(set(reached)) == EXTRA - 1
    assert not {got, answered} & set(reached)
    assert OutboxMessage.objects.filter(purpose="initial").count() == EXTRA


def test_the_offer_waits_while_the_stopped_send_is_still_going_out(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Held emails of the stopped send not yet cancelled: the button is
    unavailable with the waiting words as its reason, and a preview posted
    anyway offers no confirmation."""
    harness, path = families
    admin, _ = signed_in()
    _one_batch(monkeypatch)

    def stop_after_first(count):
        """Stop the send as soon as the first message is sent."""
        if count == 1:
            stop_as_admin(harness.campaign)

    provider = Provider(on_call=stop_after_first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    start = invitation().current_revision.due_at
    with campaign_clock(start):
        send_everything(harness, path)
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "sending"
        assert 'aria-describedby="send-rest-reason"' in page
        words = f"Waiting for {EXTRA} emails of this send to finish going out."
        assert words in page
        assert (
            '<button type="submit"'
            not in page.split('class="send-rest-offer"')[1][:1500]
        )
        preview = post(admin, action="rest_preview")
        body = preview.content.decode()
        assert 'data-rest-blocked="sending"' in body and words in body
        assert 'name="token"' not in body and "Keep it stopped</button>" in body
    assert not requested().exists()


def test_an_email_not_sure_it_arrived_blocks_the_preview_and_the_confirmation(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The stopped send's first email is not sure it arrived: the line and
    the preview say to resolve it on Sent mail first, linked to its view.
    A confirmation of a preview made before an email became unsure is
    refused, and nothing is recorded. The email's page names the way on when
    nobody can tell (#4113): recorded as not sent with No, its Family gets
    the new send too."""
    harness, path = families
    admin, _ = signed_in()
    provider, reached, later = stopped_after_first(
        harness, path, monkeypatch, provider=Provider(Status.UNKNOWN)
    )
    words = "1 email of this send is not sure it arrived. Resolve it on"
    with campaign_clock(later):
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "unknown" and words in page
        assert "?state=delivery_unknown" in page.split("data-rest-slot")[1]
        body = post(admin, action="rest_preview").content.decode()
        assert 'data-rest-blocked="unknown"' in body and words in body
        assert 'name="token"' not in body
        assert not requested().exists()
        unsure = emails_of(invitation()).get(state="delivery_unknown")
        shown = admin.get(reverse("admin:delivery", args=[unsure.pk]))
        assert "“No”: Send to the rest emails this Family too" in shown.content.decode()
        resolve(
            harness,
            PortalUser.objects.get(email="admin@example.org"),
            unsure,
            "confirm_unsent",
        )
        token = token_of(post(admin, action="rest_preview"))
        assert rests.binding(token)["families"] == EXTRA + 1
        assert post(admin, action="rest_confirm", token=token).status_code == 200
        assert install(harness, requested().get().pk).state == "applied"
    provider.status = Status.ACCEPTED
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
    again = emails_of(invitation())
    assert again.count() == EXTRA + 1
    assert again.get(family_id=reached).state == "delivered"
    unsure.refresh_from_db()
    assert unsure.state == "permanent_failure"


def test_a_confirmation_after_an_email_became_unsure_is_refused(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Previewed while settled; by the confirmation an email of the stopped
    send is not sure it arrived (a recovery may record one so; the database
    keeps a delivered email's state, so the recheck's count stands in): the
    confirmation rechecks the send's emails under the work lock and
    refuses, so nothing is recorded."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    real = rests.count_send

    def unsure(*args):
        """The stopped send's real counts, one email now not sure."""
        return SimpleNamespace(remaining=0, uncertain=real(*args).uncertain + 1)

    with campaign_clock(later):
        token = token_of(post(admin, action="rest_preview"))
        monkeypatch.setattr(rests, "count_send", unsure)
        refused = post(admin, action="rest_confirm", token=token)
        assert refused.status_code == 409
        body = refused.content.decode()
        assert escape(str(rests.NOT_SETTLED)) in body and "Nothing was sent." in body
    assert not requested().exists()


@pytest.mark.parametrize("families_owed", [None, 0])
def test_the_count_is_not_known_yet_and_nobody_left(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    families_owed,
):
    """While the Family list is refreshed the count is "not known yet",
    never 0, and the button says Send to the rest; with no Family left the
    line and the preview say so, with nothing to confirm."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    monkeypatch.setattr(send_rest_offer, "owed_afresh", lambda *args: families_owed)
    with campaign_clock(later):
        page = admin.get(PAGE).content.decode()
        body = post(admin, action="rest_preview").content.decode()
    if families_owed is None:
        assert "Families not reached: not known yet." in page
        assert "Families who get it: 0." not in body
        assert "Families who get it: not known yet" in body
        assert ">Send to the rest</button>" in body
        assert rests.binding(token_of_body(body))["families"] is None
    else:
        assert offer_state(page) == "nobody"
        assert escape(str(rests.NO_FAMILY)) in page
        assert "data-rest-nobody" in body and 'name="token"' not in body


def test_the_confirmation_refusals(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Tampered, another Administrator's, expired, a second request while
    one waits, no Family left by the time it is confirmed, and Staff: each
    refused, nothing more recorded; with no stopped send there is nothing
    to preview, and the recorded count is the one recounted at confirm."""
    harness, path = families
    admin, _ = signed_in()
    with campaign_clock(invitation().current_revision.due_at):
        plan()
        refused = post(admin, action="rest_preview")
        assert refused.status_code == 409
        assert escape(str(rests.NOTHING_TO_SEND)) in refused.content.decode()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    with campaign_clock(later):
        token = token_of(post(admin, action="rest_preview"))
        second = token_of(post(admin, action="rest_preview"))
        tampered = post(admin, action="rest_confirm", token=token + "x")
        assert tampered.status_code == 400
        assert 'data-rest-refused="invalid"' in tampered.content.decode()
        # Another Administrator's preview.
        real = rests.principal
        monkeypatch.setattr(
            rests, "principal", lambda *_: SimpleNamespace(identity=uuid4())
        )
        foreign = post(admin, action="rest_confirm", token=token)
        assert foreign.status_code == 403
        assert 'data-rest-refused="denied"' in foreign.content.decode()
        monkeypatch.setattr(rests, "principal", real)
        age = rests.CONTROL_PREVIEW_MAX_AGE
        monkeypatch.setattr(rests, "CONTROL_PREVIEW_MAX_AGE", -1)
        expired = post(admin, action="rest_confirm", token=token)
        assert expired.status_code == 409
        assert "Nothing was sent." in expired.content.decode()
        monkeypatch.setattr(rests, "CONTROL_PREVIEW_MAX_AGE", age)
        # Nobody left by the time it is confirmed.
        monkeypatch.setattr(rests, "owed_afresh", lambda *args: 0)
        nobody = post(admin, action="rest_confirm", token=token)
        assert nobody.status_code == 409
        assert escape(str(rests.NO_FAMILY)) in nobody.content.decode()
        assert not requested().exists()
        # The count recorded is the one recounted under the work lock.
        monkeypatch.setattr(rests, "owed_afresh", lambda *args: EXTRA - 1)
        done = post(admin, action="rest_confirm", token=token)
        assert done.status_code == 200
        assert f"recorded for {EXTRA - 1} Families" in done.content.decode()
        event = AuditEvent.objects.get(event_type=REQUESTED)
        assert event.auditcontext.context["count"] == EXTRA - 1
        # A second preview's confirmation while the first change waits.
        pending = post(admin, action="rest_confirm", token=second)
        assert pending.status_code == 409
        assert escape(str(rests.SEND_CHANGED)) in pending.content.decode()
        assert requested().count() == 1

        def closed(*_):
            """Not an Administrator (Staff): the closed refusal."""
            raise PermissionError("Not an Administrator.")

        monkeypatch.setattr(rests, "principal", closed)
        for step in (
            {"action": "rest_preview"},
            {"action": "rest_confirm", "token": second},
        ):
            denied = post(admin, **step)
            assert denied.status_code == 403
            assert "data-rest-refused" not in denied.content.decode()
    assert AuditEvent.objects.filter(event_type=REQUESTED).count() == 1


def test_a_send_changed_since_its_preview_is_refused(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A preview of a send that was sent to the rest (and stopped again)
    since: its revision is no longer the schedule's current one, so its
    confirmation is stale and records nothing."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    with campaign_clock(later):
        old = token_of(post(admin, action="rest_preview"))
        fresh = token_of(post(admin, action="rest_preview"))
        assert post(admin, action="rest_confirm", token=fresh).status_code == 200
        install(harness, requested().get().pk)
    with campaign_clock(later + timedelta(minutes=1)):
        # The new send is stopped in its turn, before planning.
        stop(harness.campaign)
        refused = post(admin, action="rest_confirm", token=old)
        assert refused.status_code == 409
        assert 'data-rest-refused="changed"' in refused.content.decode()
        assert "Nothing was sent." in refused.content.decode()
        # The new stopped send is offered on its own, although planning
        # reached no Family of it.
        assert offer_state(admin.get(PAGE).content.decode()) == "ready"
    assert requested().count() == 1


def test_two_confirmations_at_once_record_one_change(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Two previews confirmed at the same moment: the work lock orders
    them, and the second finds the first's change waiting, so only one
    schedule change is recorded."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    with campaign_clock(later):
        tokens = [token_of(post(admin, action="rest_preview")) for _ in range(2)]
        barrier, codes = Barrier(2), []

        def confirm(token):
            """Confirm one preview from its own connection."""
            try:
                barrier.wait()
                codes.append(
                    post(admin, action="rest_confirm", token=token).status_code
                )
            finally:
                connections.close_all()

        threads = [Thread(target=confirm, args=(token,)) for token in tokens]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    assert sorted(codes) == [200, 409]
    assert requested().count() == 1
    assert AuditEvent.objects.filter(event_type=REQUESTED).count() == 1


def test_a_paused_production_send_to_the_rest_waits_for_resume(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """In Production, paused: the preview and the outcome say the emails
    wait; the new send sends nothing until delivery resumes, then only the
    skipped Families, at their own addresses."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    provider, reached, later = stopped_after_first(harness, path, monkeypatch)
    control(harness.campaign, "pause")
    with campaign_clock(later):
        body = post(admin, action="rest_preview").content.decode()
        assert PAUSED_LINE in body
        assert "Testing mode" not in body
        assert f"Send to {EXTRA} Families</button>" in body
        done = post(admin, action="rest_confirm", token=token_of_body(body))
        assert done.status_code == 200
        assert (
            "Its emails start once the change is applied, and once mail "
            "resumes." in done.content.decode()
        )
        install(harness, requested().get().pk)
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        assert len(provider.calls) == 1
        control(harness.campaign, "resume")
    retry_now(OutboxMessage.objects.exclude(state="delivered"))
    with campaign_clock(later + timedelta(hours=1)):
        send_everything(harness, path)
        for message in OutboxMessage.objects.exclude(state="delivered"):
            single(harness, path, message.task_id)
    again = emails_of(invitation())
    assert {message.state for message in again} == {"delivered"}
    assert again.count() == EXTRA
    assert reached not in {message.family_id for message in again}
    assert len(provider.calls) == 1 + EXTRA
    assert ("test@example.org",) not in provider.calls


def test_a_paused_testing_send_to_the_rest_waits_for_resume(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """In Testing, paused (#2558): a Testing pause holds a rehearsal's
    emails as a Production pause holds live ones (#2555), so the preview
    says so under the Testing line and the outcome says the emails wait;
    the new send sends nothing until Resume, then only the skipped
    Families, to the Testing recipient."""
    harness, path = families
    admin, _ = signed_in()
    provider, reached, later = stopped_after_first(harness, path, monkeypatch)
    control(harness.campaign, "pause")
    with campaign_clock(later):
        body = post(admin, action="rest_preview").content.decode()
        assert "Testing mode: these emails go only to the Testing recipient." in body
        assert PAUSED_LINE in body
        assert f"Send {EXTRA} test emails</button>" in body
        done = post(admin, action="rest_confirm", token=token_of_body(body))
        assert done.status_code == 200
        assert (
            "Its emails start once the change is applied, and once mail "
            "resumes." in done.content.decode()
        )
        install(harness, requested().get().pk)
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        assert len(provider.calls) == 1
        control(harness.campaign, "resume")
    retry_now(OutboxMessage.objects.exclude(state="delivered"))
    with campaign_clock(later + timedelta(hours=1)):
        send_everything(harness, path)
        for message in OutboxMessage.objects.exclude(state="delivered"):
            single(harness, path, message.task_id)
    again = emails_of(invitation())
    assert {message.state for message in again} == {"delivered"}
    assert again.count() == EXTRA
    assert reached not in {message.family_id for message in again}
    assert len(provider.calls) == 1 + EXTRA
    assert set(provider.calls) == {("test@example.org",)}


def test_a_pause_after_the_preview_and_a_repeated_confirmation(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Previewed in Testing while unpaused, then paused (#2558): the pause
    changes what the confirmation rechecks, so it is refused in place and
    nothing is recorded; the preview requested again says the emails wait,
    and so does its outcome, read under the work lock. A repeat of that
    confirmation, which records nothing, reads the pause then too."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    waits = "Its emails start once the change is applied, and once mail resumes."
    with campaign_clock(later):
        body = post(admin, action="rest_preview").content.decode()
        assert PAUSED_LINE not in body
        stale = token_of_body(body)
        control(harness.campaign, "pause")
        refused = post(admin, action="rest_confirm", token=stale)
        assert refused.status_code == 409
        assert "Nothing was sent." in refused.content.decode()
        assert not requested().exists()
        body = post(admin, action="rest_preview").content.decode()
        assert PAUSED_LINE in body
        token = token_of_body(body)
        done = post(admin, action="rest_confirm", token=token)
        assert done.status_code == 200
        assert waits in done.content.decode()
        again = post(admin, action="rest_confirm", token=token)
        assert again.status_code == 200
        assert waits in again.content.decode()
    assert requested().count() == 1


def test_a_stop_mid_batch_then_a_production_pause(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Stopped mid-batch in Production, then live delivery paused while the
    rest of the batch is still held: the line waits for those emails, with
    the button unavailable; once they are cancelled as stopped it is ready,
    and the preview says the new send waits for the pause."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    _one_batch(monkeypatch)

    def stop_after_first(count):
        """Stop the send as soon as the first message is sent."""
        if count == 1:
            stop_as_admin(harness.campaign)

    provider = Provider(on_call=stop_after_first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    start = invitation().current_revision.due_at
    with campaign_clock(start):
        send_everything(harness, path)
    control(harness.campaign, "pause")
    with campaign_clock(start):
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "sending"
        assert 'aria-disabled="true"' in page.split('class="send-rest-offer"')[1]
        assert f"Waiting for {EXTRA} emails of this send to finish going out." in page
    held = list(OutboxMessage.objects.exclude(state="delivered"))
    retry_now(held)
    later = start + timedelta(hours=1)
    with campaign_clock(later):
        for message in held:
            single(harness, path, message.task_id)
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "ready", page.split("data-rest-slot")[1][:800]
        body = post(admin, action="rest_preview").content.decode()
        assert PAUSED_LINE in body
        assert token_of_body(body)
    assert len(provider.calls) == 1


def test_a_reminder_is_sent_to_the_rest(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Every Family got the invitation; the first reminder is stopped after
    one Family got it. Sent to the rest, the new reminder goes to the
    Families the stop skipped only, and it names no reminders behind it."""
    harness, path = families
    admin, _ = signed_in()
    add_reminder(harness)
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(invitation().current_revision.due_at):
        send_everything(harness, path)
    # Delivered at the invitation's time, before the reminder's (#2563).
    stamp_deliveries(invitation().current_revision.due_at)
    assert len(provider.calls) == EXTRA + 1
    reminder = schedule("reminder")
    _, reached, later = stopped_after_first(
        harness, path, monkeypatch, provider=provider, definition=reminder
    )
    with campaign_clock(later):
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "ready" and "Reminder email stopped" in page
        body = post(admin, action="rest_preview").content.decode()
        assert f"Families who get it: {EXTRA}." in body
        assert escape(str(rests.REMINDERS_SKIPPED)) not in body
        assert str(rests.REMINDER_LATE) in body
        assert (
            post(admin, action="rest_confirm", token=token_of_body(body)).status_code
            == 200
        )
        assert install(harness, requested().get().pk).state == "applied"
    renewed = ScheduleDefinition.objects.select_related("current_revision").get(
        pk=reminder.pk
    )
    assert renewed.current_revision.due_at == later
    made_at(renewed, later)
    made = OutboxMessage.objects.order_by("-created_at").first().created_at
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
    again = emails_of(renewed, since=made)
    assert again.count() == EXTRA
    assert {message.state for message in again} == {"delivered"}
    assert reached not in {message.family_id for message in again}


def test_a_newer_stop_with_nobody_left_does_not_hide_an_older_one(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The invitation is stopped after one Family got it; then the first
    reminder, which only that Family is owed, is stopped too, so no Family
    is left to email from it. The newer stop no longer hides the older
    one: the line and the preview name the invitation, and it is ready
    although the reminder's
    time has passed (#2563). Once the rest got the invitation, the line
    names the reminder with nobody left: the Families reached late skip
    it."""
    harness, path = families
    admin, _ = signed_in()
    add_reminder(harness)
    provider, _, _ = stopped_after_first(harness, path, monkeypatch)
    reminder = schedule("reminder")
    _, _, later = stopped_after_first(
        harness, path, monkeypatch, provider=provider, definition=reminder
    )
    assert len(provider.calls) == 2
    with campaign_clock(later):
        # The reminder's own state is nobody left; it is not the one named.
        assert (
            send_rest_offer.owed_afresh(
                harness.campaign.pk, reminder.pk, "reminder", "testing", 0
            )
            == 0
        )
        page = admin.get(PAGE).content.decode()
        line = page.split("data-rest-slot")[1]
        assert offer_state(page) == "ready"
        assert "Invitation email stopped" in line
        assert "Reminder email stopped" not in line
        assert f"{EXTRA} Families not reached." in line
        body = post(admin, action="rest_preview").content.decode()
        assert body.split("data-rest-context>")[1].startswith("Invitation email")
        assert escape(str(rests.REMINDERS_SKIPPED)) in body
        assert (
            post(admin, action="rest_confirm", token=token_of_body(body)).status_code
            == 200
        )
        assert install(harness, requested().get().pk).state == "applied"
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        stamp_deliveries(later + timedelta(minutes=1))
        # The rest got the invitation and nothing of the stopped reminder:
        # their occurrences of it are skipped as stopped.
        assert len(provider.calls) == 2 + EXTRA
        rest = ScheduleOccurrence.objects.filter(
            revision_id=reminder.current_revision_id
        ).exclude(state="succeeded")
        assert rest.count() == EXTRA
        assert set(rest.values_list("state", "reason")) == {("skipped", "send_stopped")}
        page = admin.get(PAGE).content.decode()
        line = page.split("data-rest-slot")[1]
        assert offer_state(page) == "nobody"
        assert "Reminder email stopped" in line
        assert escape(str(rests.NO_FAMILY)) in line


def pending_change(harness, patch):
    """Record (not apply) a configuration request of ``patch``."""
    return record_request(
        base_digest=harness.service.store.active().digest,
        patch=patch,
        actor_id=uuid4(),
        request_key=uuid4(),
        correlation_id=uuid4(),
    )


def test_a_schedule_edit_recorded_while_send_to_the_rest_waits(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A schedule edit of the stopped schedule recorded while Send to the
    rest waits to be applied: the line keeps saying Send to the rest is
    being applied; the first applied wins, the edit made on the old
    configuration is not applied over it, and the new send reaches only the
    skipped Families once."""
    harness, path = families
    admin, _ = signed_in()
    _, reached, later = stopped_after_first(harness, path, monkeypatch)
    stopped = invitation()
    with campaign_clock(later):
        body = post(admin, action="rest_preview").content.decode()
        assert (
            post(admin, action="rest_confirm", token=token_of_body(body)).status_code
            == 200
        )
        edit = pending_change(
            harness,
            [
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(stopped.pk),
                    "values": {"time": "23:00:00"},
                }
            ],
        )
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "pending"
        assert install(harness, requested().get().pk).state == "applied"
        assert install(harness, edit.request_id).state != "applied"
    renewed = invitation()
    assert renewed.current_revision.due_at == (
        stopped.current_revision.due_at - timedelta(minutes=1)
    )
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
    again = emails_of(renewed)
    assert again.count() == EXTRA
    assert reached not in {message.family_id for message in again}


def test_a_pending_change_to_the_email_refuses_send_to_the_rest(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A Pages and emails change to the stopped send's email, recorded but
    not applied: the line and the preview say a change to this email waits,
    with the change's status linked, and a confirmation of an earlier
    preview is refused in those words, so Send to the rest never sends text
    other than what its preview showed."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    with campaign_clock(later):
        token = token_of(post(admin, action="rest_preview"))
        document = harness.service.store.active().document()
        template = invitation().current_revision.values["template_version"]
        previous = next(
            row for row in document["sections"]["content"] if row["id"] == template
        )
        values = previous["values"] | {"subject": "A corrected subject"}
        campaign = harness.campaign
        patch, affected = revision_patch(document, campaign, previous, values)
        assert affected
        receipt = pending_change(harness, patch)
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "changing"
        assert escape(str(rests.CHANGE_WAITING)) in page
        assert f"/admin/changes/{receipt.request_id}" in page
        body = post(admin, action="rest_preview").content.decode()
        assert 'data-rest-blocked="changing"' in body and 'name="token"' not in body
        refused = post(admin, action="rest_confirm", token=token)
        assert refused.status_code == 409
        assert escape(str(rests.CHANGE_WAITING)) in refused.content.decode()
    assert not requested().exists()


def test_send_to_the_rest_says_that_another_change_waits(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A change of something else still waits: the preview says so above its
    button, since Send to the rest is recorded behind it and then fails, with
    nothing sent (#4103)."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    monkeypatch.setattr(change_waits, "WAITING_SECONDS", 0)
    with campaign_clock(later):
        body = post(admin, action="rest_preview").content.decode()
        assert "data-review-earlier" not in body
        parish = harness.service.store.active().document()["sections"]["parish"][0]
        first = pending_change(
            harness,
            [
                {
                    "operation": "update",
                    "section": "parish",
                    "id": parish["id"],
                    "values": {"name": "Another name"},
                }
            ],
        )
        body = post(admin, action="rest_preview").content.decode()
        notice = body.index("data-review-earlier")
        assert notice < body.index("data-rest-final")
        assert "Choose Keep it stopped." in body[notice:]
        token = token_of_body(body)
        assert post(admin, action="rest_confirm", token=token).status_code == 200
        rest = requested().get().pk
        assert install(harness, first.request_id).state == "applied"
        assert install(harness, rest).failure_code == "stale_base"
        assert offer_state(admin.get(PAGE).content.decode()) == "ready"


def test_pk_admin_post_sends_to_the_rest_as_the_page_does(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """``pk-admin get mail_queue`` offers Send to the rest; posting it draws
    the page's review with its count, changing nothing; its Send needs
    ``--yes`` (a privileged action), passes the fresh gate and records the
    change and the page's event once; the same form again records nothing
    more (#2780)."""
    from .admin_cli_helpers.generic import form
    from .admin_cli_helpers.generic import runner as generic_runner
    from .test_admin_generic_postgresql import page_out

    harness, path = families
    signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    run = generic_runner(auth_service, monkeypatch, tmp_path, harness.rings)
    _, secret, _ = paired(auth_service)
    gate = AuditEvent.objects.filter(event_type="automation_fresh_gate")
    with campaign_clock(later):
        code, queue, summary = page_out(run, "get", "mail_queue", secret=secret)
        assert code == 0, summary
        assert form(queue, "rest_preview")["available"]
        code, review, summary = page_out(
            run,
            "post",
            "--from",
            run.save(queue, "queue"),
            "--form",
            "rest_preview",
            secret=secret,
        )
        assert code == 0, summary
        assert form(review, "rest_confirm")["available"]
        saved = run.save(review, "review")
        argv = ("post", "--from", saved, "--form", "rest_confirm")
        code, _, summary = page_out(run, *argv, secret=secret)
        assert code == 4 and summary["error"]["code"] == "confirmation_required"
        assert not requested().exists() and not gate.exists()
        for _ in range(2):
            code, _, summary = page_out(run, *argv, "--yes", secret=secret)
            assert code == 0, summary
        assert requested().count() == 1
        assert AuditEvent.objects.filter(event_type=REQUESTED).count() == 1
