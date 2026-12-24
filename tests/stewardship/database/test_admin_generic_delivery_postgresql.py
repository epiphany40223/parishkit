"""Sent mail, its resolutions and refused addresses through ``pk-admin get``/``post``.

#2780 retired ``delivery list``, ``delivery show``, ``delivery resolve``,
``delivery resend``, ``delivery refusals``, ``delivery refusal-show``,
``delivery refusal-clear`` and ``delivery bounce-report``. Each page's
whole flow works through the generic interface (#2779), proved here end
to end on the restricted web login: Sent mail and one email read, an
uncertain email marked delivered, one sent again (a Family email, so the
command loads the web's Family keyrings), a refused address read and
cleared, and a bounce reported. Every one of these pages shows Family
contact details, so each is read and posted to ``--out`` from a
full-scope session. Each answer is keyed by the request key its form
carries, so posting the same form again changes nothing more.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json

import pytest

from parishkit.stewardship.accounts.authentication import runtime
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.jobs.delivery_resolution_models import DeliveryResolution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.recipient_models import (
    RecipientRefusal,
    RecipientRefusalResolution,
)

from .admin_cli_helpers.delivery import NOTE, credentials
from .admin_cli_helpers.generic import runner
from .automation_builders import paired
from .campaign_builders import campaign_clock
from .response_builders import activate_response_service
from .test_admin_generic_postgresql import page_out
from .test_admin_generic_test_sends_postgresql import rings
from .test_bounce_report_postgresql import ADDRESS, delivered
from .test_delivery_resolution_postgresql import failed_delivery
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_recipient_suppressions_postgresql import refused, remember

pytestmark = pytest.mark.django_db(transaction=True)


def answer(document, action):
    """The Mail message page's one answer form that posts ``action``."""
    [found] = [
        item
        for item in document["forms"]
        if (item.get("hidden") or {}).get("action") == action
        and item["target"]["page"] == "delivery_resolve"
    ]
    return found


def posting_to(document, page):
    """The page's one form that posts to the route ``page``."""
    [found] = [item for item in document["forms"] if item["target"]["page"] == page]
    return found


def due():
    """The fixture invitation's due time, the campaign clock to read on."""
    return ScheduleDefinition.objects.get().current_revision.due_at


def test_sent_mail_is_read_and_an_email_marked_delivered(
    family_mail, google, monkeypatch, tmp_path
):
    """Sent mail lists the uncertain email under its filter; its page asks
    what was found, and "It was sent" with a note marks it delivered."""
    with campaign_clock(due()):
        message = failed_delivery(family_mail)
        service = runtime()
        run = runner(service, monkeypatch, tmp_path, family_mail.rings)
        _, secret, row = paired(service)
        code, listed, summary = page_out(
            run, "get", "deliveries", "state=delivery_unknown", secret=secret
        )
        assert code == 0, summary
        assert str(message.pk) in json.dumps(listed["tables"])
        code, others, summary = page_out(
            run, "get", "deliveries", "state=delivered", secret=secret
        )
        assert code == 0 and str(message.pk) not in json.dumps(others["tables"])
        code, shown, summary = page_out(
            run, "get", "delivery", f"message_id={message.pk}", secret=secret
        )
        assert code == 0, summary
        accept = answer(shown, "accept")
        assert {field["name"] for field in accept["fields"]} == {"note"}
        saved = run.save(shown, "delivery")
        for _ in range(2):
            code, landed, summary = page_out(
                run,
                "post",
                "--from",
                saved,
                "--form",
                accept["id"],
                f"note={NOTE}",
                secret=secret,
            )
            assert code == 0, summary
            assert landed["page"]["name"] == "delivery"
        [receipt] = DeliveryResolution.objects.all()
        assert str(receipt.pk) == accept["hidden"]["command_id"]
        assert receipt.action == "accept" and receipt.evidence_note == NOTE
        assert receipt.actor_id == row.principal_id
        message.refresh_from_db()
        assert message.state == "delivered"


def test_an_uncertain_family_email_is_sent_again(
    family_mail, google, monkeypatch, tmp_path
):
    """ "It was not sent", then "Send it again" with its duplicate-risk tick:
    one fresh render and retry task, the web's Family keyrings loaded for
    it, the Family's code and links unchanged; the same form again sends
    nothing more."""
    with campaign_clock(due()):
        message = failed_delivery(family_mail)
        before = credentials()
        render_id = message.render_id
        service = runtime()
        run = runner(service, monkeypatch, tmp_path, family_mail.rings)
        _, secret, _ = paired(service)
        code, shown, summary = page_out(
            run, "get", "delivery", f"message_id={message.pk}", secret=secret
        )
        assert code == 0, summary
        resend = answer(shown, "resend")
        assert {field["name"] for field in resend["fields"]} == {
            "note",
            "duplicate_acknowledged",
        }
        saved = run.save(shown, "delivery")
        argv = ("post", "--from", saved, "--form", resend["id"], f"note={NOTE}")
        # The tick alone is refused before anything is sent (#3762).
        ticked = (*argv, "duplicate_acknowledged=yes")
        code, _, summary = page_out(run, *ticked, secret=secret)
        assert code == 4, summary
        assert summary["error"]["code"] == "confirmation_required"
        # Without the tick the page refuses it, as it does a browser's.
        code, _, summary = page_out(run, *argv, "--yes", secret=secret)
        assert code == 1 and summary["error"]["code"] == "invalid", summary
        assert not DeliveryResolution.objects.exists()
        for _ in range(2):
            code, _, summary = page_out(run, *ticked, "--yes", secret=secret)
            assert code == 0, summary
        [receipt] = DeliveryResolution.objects.all()
        assert receipt.action == "resend" and receipt.duplicate_acknowledged
        message.refresh_from_db()
        assert message.state == "pending" and message.render_id != render_id
        assert TaskRun.objects.filter(root_id=message.task_id).count() == 2
        assert OutboxMessage.objects.count() == 1
        assert ("general_encryption", "family_code_mac", "token_public") in run.loaded
        assert credentials() == before


def test_a_refused_address_is_read_and_cleared(
    response_service, auth_service, google, monkeypatch, tmp_path
):
    """Refused addresses lists the refusal; its page's verified clearance,
    posted with the tick and a note, clears it once."""
    harness = activate_response_service(response_service)
    refusal = remember(refused(harness))
    run = runner(auth_service, monkeypatch, tmp_path, rings())
    _, secret, row = paired(auth_service)
    code, listed, summary = page_out(
        run, "get", "delivery_refusals", "duid=1", secret=secret
    )
    assert code == 0, summary
    assert str(refusal.pk) in json.dumps(listed)
    code, shown, summary = page_out(
        run, "get", "delivery_refusal", f"refusal_id={refusal.pk}", secret=secret
    )
    assert code == 0, summary
    clear = posting_to(shown, "delivery_refusal_clear")
    saved = run.save(shown, "refusal")
    argv = ("post", "--from", saved, "--form", clear["id"], f"note={NOTE}")
    argv += ("verified=yes",)
    # The tick alone is refused before anything is sent (#3762).
    code, _, summary = page_out(run, *argv, secret=secret)
    assert code == 4 and summary["error"]["code"] == "confirmation_required"
    assert not RecipientRefusalResolution.objects.exists()
    for _ in range(2):
        code, _, summary = page_out(run, *argv, "--yes", secret=secret)
        assert code == 0, summary
    [receipt] = RecipientRefusalResolution.objects.all()
    assert str(receipt.pk) == clear["hidden"]["command_id"]
    assert receipt.reason == "verified_admin" and receipt.evidence_note == NOTE
    assert receipt.actor_id == row.principal_id


def test_a_bounce_is_reported_from_the_email_page(
    response_service, auth_service, google, monkeypatch, tmp_path
):
    """A delivered email's page offers Report a bounced address; posting it
    with the address, a note and the tick sets that address aside once."""
    harness = activate_response_service(response_service)
    status = delivered(harness)
    message = OutboxMessage.objects.get(pk=status.message_id)
    run = runner(auth_service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(auth_service)
    code, shown, summary = page_out(
        run, "get", "delivery", f"message_id={message.pk}", secret=secret
    )
    assert code == 0, summary
    report = posting_to(shown, "delivery_bounce_report")
    saved = run.save(shown, "delivery")
    argv = ("post", "--from", saved, "--form", report["id"])
    argv += (f"address={ADDRESS}", f"note={NOTE}", "observed=yes")
    # The tick alone is refused before anything is sent (#3762).
    code, _, summary = page_out(run, *argv, secret=secret)
    assert code == 4 and summary["error"]["code"] == "confirmation_required"
    assert not RecipientRefusal.objects.exists()
    for _ in range(2):
        code, _, summary = page_out(run, *argv, "--yes", secret=secret)
        assert code == 0, summary
    [refusal] = RecipientRefusal.objects.all()
    assert refusal.kind == "reported_bounce"
