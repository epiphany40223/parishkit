"""Try again now for many emails that failed before they were sent (#3916).

Through Sent mail itself, as an Administrator's browser posts it, with the
real web login and guards and a fake mail service. What matters most: no
Family ever gets a second copy, whoever acts, however often and whenever.
"""

import re
from collections import Counter
from threading import Barrier, Thread

import pytest
from django.db import connections
from django.db.models import F
from django.urls import reverse
from django.utils.html import escape

from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import (
    delivery_bulk,
    delivery_resolution,
    delivery_views,
    family_mail_delivery_tasks,
)
from parishkit.stewardship.jobs.delivery_metadata import FAILED_SENDING
from parishkit.stewardship.jobs.delivery_resolution_models import DeliveryResolution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage

from .auth_builders import auth_service, google, signed_in, unguarded  # noqa: F401
from .campaign_builders import campaign_clock
from .task_logins import web_login
from .test_family_mail_bulk_postgresql import (
    EXTRA,
    Provider,
    due,
    families,  # noqa: F401
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import production, stop
from .test_outbox_boundaries_postgresql import control
from .test_setup_views_postgresql import post
from .test_stuck_mail_postgresql import administrator, end_run, resolve, shown

pytestmark = pytest.mark.django_db(transaction=True)
NOTE = "The template was repaired."
COUNT = EXTRA + 1


@pytest.fixture
def failed(families, auth_service, google, monkeypatch):  # noqa: F811
    """A Production invitation whose every email failed before it was sent:
    the harness, the mail credential, the signed-in browser and the emails'
    ids, on the send's day."""
    harness, path = families
    harness = production(harness)
    browser, _ = signed_in()
    monkeypatch.setattr(
        delivery_views,
        "_retry_inputs",
        lambda purpose: dict(
            general=harness.rings.general,
            public=harness.rings.public,
            public_origin="http://localhost:8000",
        ),
    )
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        ids = list(
            OutboxMessage.objects.order_by("created_at", "id").values_list(
                "pk", flat=True
            )
        )
        assert len(ids) == COUNT
        for message_id in ids:
            end_run(message_id)
        yield harness, path, browser, ids


def sent_mail(browser, **values):
    """Post one bulk step to Sent mail."""
    with web_login():
        return post(browser, reverse("admin:deliveries"), values)


def review(browser, *ids, **values):
    """Try again now's review of the ticked rows ``ids``."""
    fields = dict(action="preview", kind="retry_unsent", scope="page") | values
    if ids:
        fields["delivery"] = [str(each) for each in ids]
    return sent_mail(browser, **fields)


def apply(browser, reviewed, **values):
    """The review dialog's accept button."""
    token = reviewed.context["review"]["token"]
    return sent_mail(
        browser, **(dict(action="confirm", preview=token, note=NOTE)) | values
    )


def runs():
    """How many runs each email's delivery task has had."""
    tasks = dict(OutboxMessage.objects.values_list("task_id", "pk"))
    found = Counter(
        TaskRun.objects.filter(root_id__in=tasks).values_list("root_id", flat=True)
    )
    return {tasks[root]: count for root, count in found.items()}


def left_out(answer):
    """The result's skipped emails, as ``{reason: count}``; its words, taken
    from the email's own page, are in the answer."""
    result = answer.context["bulk_result"]
    html = answer.content.decode()
    for words, count in result.skipped_because:
        assert f"<li>{count}: {escape(str(words))}</li>" in html
    return dict(result.reasons)


def test_many_are_tried_again_and_reach_each_family_once(failed, monkeypatch):
    """Select all matching, one note: every email that still may go is set
    going once, the others are left out with their reasons, a repeated post
    adds nothing, and each Family gets one copy."""
    harness, path, browser, ids = failed
    with web_login():
        page = browser.get(reverse("admin:deliveries"), {"state": "stuck"})
    rows = {row["id"]: row["bulk_kind"] for row in page.context["table"].rows}
    assert rows == dict.fromkeys(ids, "retry_unsent")
    reviewed = review(browser, scope="matching", state="stuck", mode="production")
    assert b"Try 6 emails again now?" in reviewed.content
    # Since the review: one Family's address is gone, one answered, and
    # somebody else tried one again on its own page.
    unreachable, answered, handled = ids[:3]
    families_of = dict(OutboxMessage.objects.values_list("pk", "family_id"))
    with unguarded():
        FamilyCampaign.objects.filter(pk=families_of[unreachable]).update(
            email_deliverable=False
        )
        FamilyCampaign.objects.filter(pk=families_of[answered]).update(
            effective_submission_id=ids[0]
        )
    message = OutboxMessage.objects.get(pk=handled)
    resolve(harness, administrator(), message, "retry_unsent")

    # And one, in the middle, can't be made again.
    broken, prepare = ids[4], delivery_resolution._prepare

    def preparing(message, **inputs):
        """The real preparation, except for ``broken``."""
        if message.pk == broken:
            raise ValueError("Its subject can't be rendered.")
        return prepare(message, **inputs)

    monkeypatch.setattr(delivery_resolution, "_prepare", preparing)
    done = apply(browser, reviewed)
    result = done.context["bulk_result"]
    assert (result.newly, result.skipped, result.remaining) == (2, 4, 0)
    assert left_out(done) == {
        "family_unreachable": 1,
        "family_responded": 1,
        "changed": 1,
        "failed": 1,
    }
    assert b"Trying 2 emails again." in done.content
    expected = dict.fromkeys(ids, 2) | {unreachable: 1, answered: 1, broken: 1}
    assert runs() == expected
    # Each its own record and audit event, beside the one of the whole.
    records = DeliveryResolution.objects.filter(action="retry_unsent")
    assert records.filter(evidence_note=NOTE).count() == 2
    events = AuditEvent.objects.values_list("event_type", flat=True)
    counted = Counter(events)
    assert counted["delivery_resolution_retry_unsent"] == 3
    assert counted["delivery_bulk_resolved"] == 1

    # The same post again, and an old page's selection: nothing is added.
    again = apply(browser, reviewed)
    assert again.status_code == 409 and again.context["refused"] == "changed"
    assert review(browser, *ids[3:]).status_code == 409
    assert runs() == expected

    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    send_all(harness, path)
    send_all(harness, path)
    assert len(provider.calls) == len(set(provider.keys)) == 3
    assert [shown(each) for each in ids[2:]].count("delivered") == 3
    assert shown(broken) == "stuck"
    # Each Delivery choice lists its own part of Failed.
    for state, listed in (("stuck", 3), ("permanent_failure", 3), (FAILED_SENDING, 0)):
        with web_login():
            page = browser.get(reverse("admin:deliveries"), {"state": state})
        assert len(page.context["table"].rows) == listed, state


def test_a_pause_and_a_stop_leave_every_email_out(failed):
    """Each says why, in the words of the email's own page."""
    harness, _path, browser, ids = failed
    reviewed = review(browser, *ids)
    control(harness.campaign, "pause")
    assert left_out(apply(browser, reviewed)) == {"paused": COUNT}
    # While mail is paused the page gives none of them a box.
    with web_login():
        assert delivery_bulk.candidates("retry_unsent") == []
    stop(harness.campaign)
    assert left_out(apply(browser, reviewed)) == {"send_stopped": COUNT}
    assert set(runs().values()) == {1}
    assert not DeliveryResolution.objects.exists()


def test_an_email_that_may_have_arrived_is_never_part_of_it(failed, monkeypatch):
    """Not while it is Not sure it arrived, and not after somebody sent it
    again on its page and that try failed before it was sent: the first try
    may have arrived. Its own page still offers Try again now."""
    harness, path, browser, ids = failed
    first = OutboxMessage.objects.get(pk=ids[0])
    resolve(harness, administrator(), first, "retry_unsent")
    unsure = Provider(Status.UNKNOWN)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", unsure)
    newest = TaskRun.objects.filter(root_id=first.task_id).latest("retry_sequence")
    single(harness, path, newest.pk)

    def refused():
        """It has no such box, and a hand-made selection of it is refused."""
        with web_login():
            available = delivery_bulk.selectable()
        assert available.get(first.pk, {}).get("kind") != "retry_unsent"
        assert review(browser, first.pk).status_code == 409
        assert review(browser, *ids).status_code == 409

    first.refresh_from_db()
    assert first.state == "delivery_unknown" and len(unsure.calls) == 1
    refused()
    resolve(harness, administrator(), first, "resend")
    end_run(first.pk)
    assert shown(first.pk) == "stuck"
    refused()
    with web_login():
        page = browser.get(reverse("admin:delivery", args=[first.pk]))
    assert b'name="action" value="retry_unsent"' in page.content
    assert review(browser, *ids[1:]).status_code == 200


@pytest.mark.parametrize("reviews", [1, 2])
def test_two_at_once_try_each_email_again_once(failed, reviews):
    """The same review posted twice at the same moment, or two people's
    reviews of the same emails: one new run for each email."""
    _harness, _path, browser, ids = failed
    tokens = [review(browser, *ids).context["review"]["token"] for _ in range(reviews)]
    tokens = (tokens * 2)[:2]
    start, answers = Barrier(2), []

    def run(token):
        """One accept, started together with the other."""
        try:
            start.wait()
            answers.append(
                post(
                    browser,
                    reverse("admin:deliveries"),
                    dict(action="confirm", preview=token, note=NOTE),
                )
            )
        finally:
            connections.close_all()

    with web_login():
        connections.close_all()
        threads = [Thread(target=run, args=(token,)) for token in tokens]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
    assert len(answers) == 2
    # Both answers are a result, or the later one of the same review is
    # refused as already applied. Their counts are read from the pages: the
    # test client's ``context`` mixes answers drawn at the same moment.
    pages = [each.content.decode() for each in answers if each.status_code == 200]
    assert pages
    if reviews == 2:
        counts = [re.search(r"Trying (\d+) emails? again\.", page) for page in pages]
        assert sum(int(found[1]) for found in counts if found) == COUNT
    assert runs() == dict.fromkeys(ids, 2)
    assert DeliveryResolution.objects.count() == COUNT


def test_only_an_administrator_may(failed, monkeypatch):
    """Somebody who loses access as the accept starts sets nothing going:
    each email asks again who is acting."""
    _harness, _path, browser, ids = failed
    reviewed = review(browser, *ids)
    original = delivery_bulk.apply_preview

    def disabled(*args, **kwargs):
        """The page admitted the Administrator, who is then disabled."""
        PortalUser.objects.update(disabled=True, version=F("version") + 1)
        return original(*args, **kwargs)

    monkeypatch.setattr(delivery_bulk, "apply_preview", disabled)
    token = reviewed.context["review"]["token"]
    values = dict(action="confirm", preview=token, note=NOTE)
    assert post(browser, reverse("admin:deliveries"), values).status_code == 403
    assert set(runs().values()) == {1}
    assert not DeliveryResolution.objects.exists()
