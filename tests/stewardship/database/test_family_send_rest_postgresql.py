"""Send to the rest (#2546): a stopped send's skipped Families, emailed.

Each test stops a Family send as Stop this send's tests do (#531), then
previews and confirms Send to the rest through the Mail queue page or
``pk-admin``. Confirming records a schedule change; the configuration
installer applies it as a new revision, a new and unstopped send, which
the real restricted logins plan and send to the synthetic Families with a
fake provider. The Families the stopped send reached are never emailed
again. See the background-processing spec, "Sending a stopped send to the
rest".
"""

import re
from datetime import timedelta
from threading import Barrier, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connections
from django.utils.html import escape

from parishkit.stewardship.accounts import family_send_rest_commands as rests
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.jobs import family_mail_delivery_tasks
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.send_progress import read_send

from .auth_builders import auth_service, google, signed_in  # noqa: F401
from .automation_builders import paired
from .campaign_builders import campaign_clock
from .test_admin_test_sample_cli_postgresql import runner
from .test_family_mail_bulk_postgresql import (
    EXTRA,
    Provider,
    _one_batch,
    families,  # noqa: F401
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import (
    production,
    retry_now,
    stop,
    stop_as_admin,
)
from .test_outbox_boundaries_postgresql import control

pytestmark = pytest.mark.django_db(transaction=True)

PAGE = "/admin/mail/queue/"
OFFER = 'value="rest_preview"'
REQUESTED = "family_send_rest_requested"


def requested():
    """The schedule changes Send to the rest recorded (the fixture's own
    setup recorded other configuration requests)."""
    return ConfigurationChangeRequest.objects.filter(
        pk__in=AuditEvent.objects.filter(event_type=REQUESTED).values("subject_id")
    )


def invitation():
    """The invitation schedule, with its current revision."""
    return ScheduleDefinition.objects.select_related("current_revision").get(
        kind="initial"
    )


def post(client, **fields):
    """Post one step to the Mail queue page, as its forms do."""
    return client.post(
        PAGE, {"csrfmiddlewaretoken": client.cookies["pk_admin_csrf"].value, **fields}
    )


def token_of(response):
    """The preview's signed binding, from its confirm form."""
    return re.search(r'name="token" value="([^"]+)"', response.content.decode())[1]


def stopped_after_first(harness, path, monkeypatch, provider=None):
    """Send the invitation until its first email lands, then stop it.

    The rest of the batch is held definitely unsent, then cancelled as
    stopped once each hold is due, so nothing of the stopped send is still
    going out. Returns the provider, the Family that was reached and the
    time the stopped send settled (an hour after it fell due).
    """
    _one_batch(monkeypatch)

    def stop_after_first(count):
        """Stop the send as soon as the first message is sent."""
        if count == 1:
            stop_as_admin(harness.campaign)

    provider = provider or Provider()
    provider.on_call = stop_after_first
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    start = invitation().current_revision.due_at
    with campaign_clock(start):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    held = list(OutboxMessage.objects.exclude(state="delivered"))
    retry_now(held)
    later = start + timedelta(hours=1)
    with campaign_clock(later):
        for message in held:
            single(harness, path, message.task_id)
    provider.on_call = None
    reached = OutboxMessage.objects.get(state="delivered").family_id
    return provider, reached, later


def install(harness, request_id):
    """Apply a recorded configuration request, as the installer would."""
    return install_request(
        harness.service.store, request_id=request_id, correlation_id=uuid4()
    )


def sent_again(definition):
    """The emails of ``definition``'s current revision (the new send)."""
    return OutboxMessage.objects.filter(
        semantic_key__in=ScheduleOccurrence.objects.filter(
            revision_id=definition.current_revision_id
        ).values("pk")
    )


def test_the_mail_queue_sends_a_stopped_send_to_the_rest_in_place(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The offer, the preview and its count, Cancel, the confirm button that
    names the count, the outcome, the event, a replay, and then the new
    send: only the Families the stop skipped are emailed, in Testing only
    to the Testing recipient, and the new send can itself be stopped."""
    harness, path = families
    admin, _ = signed_in()
    provider, reached, later = stopped_after_first(harness, path, monkeypatch)
    stopped = invitation()
    with campaign_clock(later):
        page = admin.get(PAGE).content.decode()
        assert OFFER in page and 'value="stop_preview"' not in page
        preview = post(admin, action="rest_preview")
        assert preview.status_code == 200
        body = preview.content.decode()
        assert "data-rest-preview" in body
        assert f"Families who get it now: {EXTRA}." in body
        assert escape(str(rests.NOT_AGAIN)) in body
        assert escape(str(rests.REMINDERS_FOLLOW)) in body
        assert "Testing mode: these emails go only to the Testing recipient." in body
        assert f"Send to {EXTRA} Families</button>" in body
        token = token_of(preview)
        value = rests.binding(token)
        assert value["families"] == EXTRA
        assert value["revision"] == str(stopped.current_revision_id)
        # Cancel closes the preview and changes nothing.
        cancelled = post(admin, action="rest_cancel")
        assert cancelled.status_code == 200
        assert "data-rest-preview" not in cancelled.content.decode()
        assert not requested().exists()
        done = post(admin, action="rest_confirm", token=token)
        assert done.status_code == 200, done.content.decode()
        body = done.content.decode()
        assert (
            "data-rest-done" in body and "Sending the invitation to the rest." in body
        )
        request = requested().get()
        assert f"/admin/changes/{request.pk}" in body
        assert request.patch[0]["section"] == "schedules"
        assert request.patch[0]["id"] == str(stopped.pk)
        event = AuditEvent.objects.get(event_type=REQUESTED)
        assert (
            event.subject_id == request.pk
            and event.auditcontext.context["count"] == EXTRA
        )
        # While the change waits for the installer the offer is gone, and a
        # replay of the same confirmation returns the same request.
        assert OFFER not in admin.get(PAGE).content.decode()
        again = post(admin, action="rest_confirm", token=token)
        assert again.status_code == 200 and "data-rest-done" in again.content.decode()
        assert requested().count() == 1
        assert AuditEvent.objects.filter(event_type=REQUESTED).count() == 1
        assert install(harness, request.pk).state == "applied"
    # Confirming sends nothing by itself: the new send is ordinary work.
    assert len(provider.calls) == 1
    renewed = invitation()
    assert renewed.current_revision_id != stopped.current_revision_id
    assert renewed.current_revision.due_at == later
    with campaign_clock(later + timedelta(minutes=1)):
        counts = read_send(harness.campaign.pk, "testing", 0, _now())
        assert counts.stopped_at is None and counts.stoppable
        page = admin.get(PAGE).content.decode()
        assert OFFER not in page and 'value="stop_preview"' in page
        plan()
        prepare_all(harness)
        send_all(harness, path)
    again = sent_again(renewed)
    assert again.count() == EXTRA
    assert {message.state for message in again} == {"delivered"}
    assert reached not in {message.family_id for message in again}
    assert len(provider.calls) == 1 + EXTRA
    assert set(provider.calls) == {("test@example.org",)}


def test_the_offer_waits_while_the_stopped_send_is_still_going_out(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Held emails of the stopped send not yet cancelled: the button is
    unavailable with its reason, and a preview posted anyway offers no
    confirmation."""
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
        plan()
        prepare_all(harness)
        send_all(harness, path)
        page = admin.get(PAGE).content.decode()
        assert OFFER in page and 'aria-describedby="send-rest-reason"' in page
        assert "Available once this send's last emails have gone out" in page
        assert (
            '<button type="submit"'
            not in page.split('class="send-rest-offer"')[1][:600]
        )
        preview = post(admin, action="rest_preview")
        body = preview.content.decode()
        assert "data-rest-blocked" in body
        assert f"{EXTRA} emails of this send are still going out" in body
        assert 'name="token"' not in body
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
    never 0, and the button says Send to the rest; with no Family left
    there is nothing to confirm."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    monkeypatch.setattr(rests, "owed_afresh", lambda *args: families_owed)
    with campaign_clock(later):
        body = post(admin, action="rest_preview").content.decode()
    if families_owed is None:
        assert "Families who get it now: 0." not in body
        assert "Families who get it now: not known yet" in body
        assert ">Send to the rest</button>" in body
        assert rests.binding(token_of_body(body))["families"] is None
    else:
        assert escape(str(rests.NO_FAMILY)) in body
        assert 'name="token"' not in body


def token_of_body(body):
    """The preview's signed binding, from a page's text."""
    return re.search(r'name="token" value="([^"]+)"', body)[1]


def test_the_confirmation_refusals(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Tampered, another Administrator's, expired, a second request while
    one waits, and Staff: each refused, nothing more recorded; with no
    stopped send there is nothing to preview."""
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
        assert not requested().exists()
        assert post(admin, action="rest_confirm", token=token).status_code == 200
        # A second preview's confirmation while the first change waits.
        pending = post(admin, action="rest_confirm", token=second)
        assert pending.status_code == 409
        assert escape(str(rests.SEND_CHANGED)) in pending.content.decode()
        assert requested().count() == 1

        def refused(*_):
            """Not an Administrator (Staff): the closed refusal."""
            raise PermissionError("Not an Administrator.")

        monkeypatch.setattr(rests, "principal", refused)
        for step in (
            {"action": "rest_preview"},
            {"action": "rest_confirm", "token": second},
        ):
            closed = post(admin, **step)
            assert closed.status_code == 403
            assert "data-rest-refused" not in closed.content.decode()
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
        # The new stopped send is offered on its own.
        # The panel shows it although planning reached no Family of it.
        assert OFFER in admin.get(PAGE).content.decode()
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
    """In Production, paused: the preview says the emails wait; the new
    send sends nothing until delivery resumes, then only the skipped
    Families, at their own addresses."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    provider, reached, later = stopped_after_first(harness, path, monkeypatch)
    control(harness.campaign, "pause")
    with campaign_clock(later):
        body = post(admin, action="rest_preview").content.decode()
        assert "Live delivery is paused, so these emails wait until it resumes." in body
        assert "Testing mode" not in body
        assert (
            post(admin, action="rest_confirm", token=token_of_body(body)).status_code
            == 200
        )
        install(harness, requested().get().pk)
    with campaign_clock(later + timedelta(minutes=1)):
        plan()
        prepare_all(harness)
        send_all(harness, path)
        assert len(provider.calls) == 1
        control(harness.campaign, "resume")
    retry_now(OutboxMessage.objects.exclude(state="delivered"))
    with campaign_clock(later + timedelta(hours=1)):
        plan()
        prepare_all(harness)
        send_all(harness, path)
        for message in OutboxMessage.objects.exclude(state="delivered"):
            single(harness, path, message.task_id)
    again = sent_again(invitation())
    assert {message.state for message in again} == {"delivered"}
    assert again.count() == EXTRA
    assert reached not in {message.family_id for message in again}
    assert len(provider.calls) == 1 + EXTRA
    assert ("test@example.org",) not in provider.calls


def test_the_command_line_sends_to_the_rest_as_the_page_does(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """``send rest-preview`` prints the page's count and token; ``send
    rest-confirm`` asks, then records the change, the page's event and its
    own; a repeat records nothing; while it waits there is nothing left to
    preview (stale_version)."""
    harness, path = families
    signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    command = runner(auth_service, monkeypatch)
    _, secret, _ = paired(auth_service)
    with campaign_clock(later):
        code, document, _ = command("send", "rest-preview", secret=secret)
        assert code == 0, document
        result = document["result"]
        assert result["kind"] == "initial" and result["mode"] == "testing"
        assert result["families"] == EXTRA and result["blocking"] == 0
        assert result["problems"] == []
        token = result["preview"]["token"]
        for answer in (b"", b"no\n"):
            code, refused, errors = command(
                "send", "rest-confirm", "--token", token, secret=secret, answer=answer
            )
            assert code == 4 and refused["error"]["code"] == "confirmation_required"
            assert "Send the stopped invitation email in testing" in errors
            assert f"Families who get it now: {EXTRA}." in errors
            assert str(rests.NOT_AGAIN) in errors
            assert str(rests.REMINDERS_FOLLOW) in errors
        code, refused, _ = command(
            "send", "rest-confirm", "--token", token + "x", "--yes", secret=secret
        )
        assert code == 1 and refused["error"]["code"] == "invalid"
        assert not requested().exists()
        code, document, _ = command(
            "send", "rest-confirm", "--token", token, secret=secret, answer=b"yes\n"
        )
        assert code == 0, document
        request = requested().get()
        assert document["result"]["created"] is True
        assert document["result"]["families"] == EXTRA
        assert document["result"]["request"]["request_id"] == str(request.pk)
        assert AuditEvent.objects.filter(event_type=REQUESTED).count() == 1
        events = AuditEvent.objects.filter(event_type="admin_cmd_send_rest_confirm")
        assert events.count() == 1
        code, document, _ = command(
            "send", "rest-confirm", "--token", token, "--yes", secret=secret
        )
        assert code == 0 and document["result"]["created"] is False
        assert events.count() == 1
        code, document, _ = command("send", "rest-preview", secret=secret)
        assert code == 1 and document["error"]["code"] == "stale_version", document
