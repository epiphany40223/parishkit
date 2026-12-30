"""Sent mail's Needs attention lists every email the mail service refused (#4420).

The day before a reminder an Administrator settles what it lists, and Finish the
campaign counts with it. A refused email that nobody has decided on was left out of
both, so its Family was missed. The mail sender, the decisions and the pages are the
real ones; only the mail service is a stand-in.
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

from datetime import timedelta
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.delivery_metadata import by_mode
from parishkit.stewardship.jobs.delivery_reads import read_detail

from .auth_builders import auth_service, google, unguarded  # noqa: F401
from .campaign_builders import campaign_clock, close_campaign
from .test_delivery_resolution_postgresql import resolve
from .test_family_mail_bulk_postgresql import families, single  # noqa: F401
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_finish_campaign_postgresql import URL as FINISH
from .test_finish_campaign_postgresql import media, rows  # noqa: F401
from .test_resume_waits_postgresql import send  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

NEEDS_ATTENTION = f"{reverse('admin:deliveries')}?state=needs_attention&mode=production"


def attention(send):
    """The ids that Needs attention lists, which its count must agree with."""
    page = send.get(NEEDS_ATTENTION)
    assert page.status_code == 200
    found = {row["id"] for row in page.context["table"].rows}
    assert dict(by_mode("needs_attention")).get("production", 0) == len(found)
    return found


def test_a_refused_email_needs_attention_until_it_is_settled(send):
    """With no decision, with only a note, and refused again after Send it again;
    not while it is being sent again, once recorded as not sent, or once its
    campaign is archived."""
    send.settle("accept")
    assert attention(send) == set()
    refused = send.refused()
    assert attention(send) == {refused.pk}

    # "No" on its page saves a note, which decides nothing.
    resolve(send.harness, send.admin, refused, "note")
    assert attention(send) == {refused.pk}

    refused.refresh_from_db()
    again = resolve(send.harness, send.admin, refused, "retry_failed")
    refused.refresh_from_db()
    assert refused.state == "pending"
    assert attention(send) == set()
    send.provider.status = Status.PERMANENT
    single(send.harness, send.path, again.retry_task_id)
    refused.refresh_from_db()
    assert refused.state == "permanent_failure"
    assert attention(send) == {refused.pk}

    # Its page offers nothing once the campaign is archived.
    with unguarded():
        Campaign.objects.update(state="archived")
    assert attention(send) == set()


def test_recorded_as_not_sent_is_settled(send):
    """It is Failed too, but a person has decided: only the refused one is left."""
    assert attention(send) == {send.unsure.pk}
    refused = send.refused()
    assert attention(send) == {send.unsure.pk, refused.pk}
    send.settle("confirm_unsent")
    send.unsure.refresh_from_db()
    assert send.unsure.state == "permanent_failure"
    assert attention(send) == {refused.pk}


def test_an_answered_familys_refused_email_is_listed_but_never_sent_again(send):
    """Its row then has no selection box, and Select all N matching leaves it out."""
    send.settle("accept")
    refused = send.refused()

    def boxes():
        """Each listed email with what its selection box would do."""
        rows = send.get(NEEDS_ATTENTION).context["table"].rows
        return {row["id"]: row["bulk_kind"] for row in rows}

    def select_all():
        """The review of Send again for every email that the filters match."""
        return send.post(
            reverse("admin:deliveries"),
            action="preview",
            kind="retry_failed",
            scope="matching",
            state="needs_attention",
            mode="production",
        ).context

    assert boxes() == {refused.pk: "retry_failed"}
    assert select_all()["review"]["count"] == 1
    with unguarded():
        FamilyCampaign.objects.filter(pk=refused.family_id).update(
            effective_submission_id=uuid4()
        )
    assert boxes() == {refused.pk: None}
    assert select_all()["refused"] == "empty"


def test_finish_the_campaign_counts_a_refused_email_without_blocking(send):
    """Once the campaign has closed, an invitation can't be sent again, so nothing
    takes a refused one off the count. Its row is therefore Look, which may stay,
    never To do."""
    send.settle("accept")
    refused = send.refused()
    campaign = send.harness.campaign
    close_campaign(campaign, uuid4())
    with campaign_clock(campaign.active_configuration.ends_at + timedelta(hours=1)):
        page = send.get(FINISH)
        assert page.status_code == 200
        row = rows(page.content)["uncertain"]
        choices = read_detail(refused.pk, {})["choices"]
    assert row.links == {NEEDS_ATTENTION: ("Sent mail", 1)}
    assert row.words.startswith("Look")
    assert {each["choice"]: each["unavailable"] for each in choices} == {
        "send_again": "campaign_ended",
        "keep_failed": None,
    }
