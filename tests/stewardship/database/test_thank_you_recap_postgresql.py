"""The real Submit reply that draws the Family Thank You page's recap (#3092).

The page draws the pledge and the Ministries joined from the answers the tab
sent; the reply adds who the confirmation email comes from, only when the
submission queued one. These run the real CSRF-protected HTTP boundary under
the restricted web grants.
"""

from contextlib import nullcontext
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.responses.models import (
    Submission,
    SubmissionReceiptOccurrence,
)
from parishkit.stewardship.sender_name import configured_sender_name

from .auth_builders import unguarded
from .response_builders import answers_for, load_form, post, response_source, start
from .role_grants import web_login
from .test_recipient_suppressions_postgresql import refresh

pytestmark = pytest.mark.django_db(transaction=True)


def submit(harness, form, answers):
    """Post the definitive Submit and return its accepted JSON reply."""
    response = post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers},
    )
    assert response.status_code == 200, response.content
    reply = response.json()
    assert reply["accepted"] is True and set(reply) == {"accepted", "confirmation"}
    return reply


@pytest.mark.parametrize("restricted", [False, True])
def test_testing_join_reply_names_the_confirmation_from(response_service, restricted):
    """A Testing response that joins a Ministry: the reply names the From of
    the receipt it queued (routed to the Testing recipient), and the stored
    answers hold the join the page recaps."""
    harness = response_service
    # Promoting the Ministry source is the worker's job, not the web role's.
    start(harness)
    with web_login() if restricted else nullcontext():
        form = load_form(harness)
        options = {row["id"]: row["name"] for row in form["ministries"]["options"]}
        assert options[9] == "Food pantry"
        answers = answers_for(form)
        answers["ministries"]["members"]["3"] = {"join": [9], "leave": []}
        reply = submit(harness, form, answers)
    row = Submission.objects.get()
    assert row.mode == "test"
    assert row.answers["ministries"]["members"]["3"]["join"] == [9]
    assert SubmissionReceiptOccurrence.objects.get(submission=row).disposition == (
        "queued"
    )
    name = configured_sender_name(row.configuration_id)
    assert name
    assert reply["confirmation"] == {
        "name": name,
        "address": "sender@example.org",
        "held": False,
    }
    # Only the From: never a recipient's address.
    assert "valid@example.org" not in str(reply)


def test_a_paused_delivery_says_the_email_is_held(live_response_service):
    """While delivery is paused the queued receipt waits for resume, so the
    reply marks it held and the page says it will be sent, not that it is on
    its way; the pause is read in the submitting transaction."""
    harness = live_response_service
    with unguarded():
        # A pause's evidence, as Pause and resume mail records it.
        Campaign.objects.filter(pk=harness.campaign.pk).update(
            delivery_paused=True,
            pause_actor_id=uuid4(),
            pause_version=1,
            paused_at=database_now(),
        )
    with web_login():
        form = load_form(harness)
        reply = submit(harness, form, answers_for(form))
    row = Submission.objects.get()
    assert row.mode == "live"
    assert SubmissionReceiptOccurrence.objects.get(submission=row).disposition == (
        "queued"
    )
    assert reply["confirmation"] == {
        "name": configured_sender_name(row.configuration_id),
        "address": "sender@example.org",
        "held": True,
    }


def test_no_deliverable_address_means_no_email_line(live_response_service):
    """With no deliverable Family-head address no receipt is queued, so the
    reply says nothing about an email and the page draws no email line."""
    harness = live_response_service
    data = response_source()
    data.members[3]["emailAddress"] = ""
    refresh(harness, data)
    with web_login():
        form = load_form(harness)
        reply = submit(harness, form, answers_for(form))
    row = Submission.objects.get()
    assert row.mode == "live"
    assert SubmissionReceiptOccurrence.objects.get(submission=row).disposition == (
        "no_deliverable_recipient"
    )
    assert reply == {"accepted": True, "confirmation": None}
