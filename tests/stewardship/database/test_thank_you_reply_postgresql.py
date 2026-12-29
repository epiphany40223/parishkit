"""The real Submit reply that the Family Thank You page is drawn from.

The reply says nothing of the confirmation email (#4165), whether the submission
queued one or not, and never recaps the response (#3627). These run the real
CSRF-protected HTTP boundary under the restricted web grants.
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

from .auth_builders import unguarded
from .response_builders import answers_for, load_form, post, response_source, start
from .role_grants import web_login
from .test_recipient_suppressions_postgresql import refresh

pytestmark = pytest.mark.django_db(transaction=True)


def submit(harness, form, answers):
    """Post the definitive Submit, whose reply only says that it was accepted."""
    response = post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers},
    )
    assert response.status_code == 200, response.content
    assert response.json() == {"accepted": True}


@pytest.mark.parametrize("restricted", [False, True])
def test_a_testing_join_queues_the_email_the_reply_leaves_out(
    response_service, restricted
):
    """A Testing response that joins a Ministry queues its receipt (routed to
    the Testing recipient) and stores the join; the reply says neither."""
    harness = response_service
    # Promoting the Ministry source is the worker's job, not the web role's.
    start(harness)
    with web_login() if restricted else nullcontext():
        form = load_form(harness)
        options = {row["id"]: row["name"] for row in form["ministries"]["options"]}
        assert options[9] == "Food pantry"
        answers = answers_for(form)
        answers["ministries"]["members"]["3"] = {"join": [9], "leave": []}
        submit(harness, form, answers)
    row = Submission.objects.get()
    assert row.mode == "test"
    assert row.answers["ministries"]["members"]["3"]["join"] == [9]
    assert SubmissionReceiptOccurrence.objects.get(submission=row).disposition == (
        "queued"
    )


def test_a_paused_delivery_still_queues_the_email(live_response_service):
    """While delivery is paused the receipt is queued all the same and waits for
    resume; the reply does not say so."""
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
        submit(harness, form, answers_for(form))
    row = Submission.objects.get()
    assert row.mode == "live"
    assert SubmissionReceiptOccurrence.objects.get(submission=row).disposition == (
        "queued"
    )


def test_no_deliverable_address_gets_the_same_reply(live_response_service):
    """With no deliverable Family-head address no receipt is queued, and the
    reply is the same."""
    harness = live_response_service
    data = response_source()
    data.members[3]["emailAddress"] = ""
    refresh(harness, data)
    with web_login():
        form = load_form(harness)
        submit(harness, form, answers_for(form))
    row = Submission.objects.get()
    assert row.mode == "live"
    assert SubmissionReceiptOccurrence.objects.get(submission=row).disposition == (
        "no_deliverable_recipient"
    )
