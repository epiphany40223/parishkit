"""An old, failed invitation beside the newer one that planning made (#4454).

The mail service refuses Family 1's invitation, its address is corrected, and
planning makes a new invitation. Dispatch sends only the newest, so the old one,
sent again, would wait until the campaign closes. Sent mail's boxes, a review
made before, the email's page and the command itself all refuse it. Whatever
becomes of the newer one, the Family still gets one invitation, and only one.

An old one that waits beside a newer one would also keep planning from making a
third. So it must not arise: sent again first, it keeps planning from making the
newer one, and at the same moment the shared lock decides.
"""

# ruff: noqa: F811 -- pytest resolves the imported fixtures by name.

from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection, connections
from django.utils.html import escape

from parishkit.stewardship.campaigns import family_schedule_planning
from parishkit.stewardship.campaigns.deliverability_recovery import message_remade
from parishkit.stewardship.campaigns.schedule_models import ScheduleOccurrence
from parishkit.stewardship.campaigns.schedule_production import (
    FamilyScheduleProducer,
)
from parishkit.stewardship.campaigns.work_locks import WORK_ORDER_LOCK
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import (
    delivery_bulk,
    delivery_resolution,
    delivery_views,
)
from parishkit.stewardship.jobs.delivery_reads import NEWER_INVITATION_TEXT
from parishkit.stewardship.jobs.delivery_resolution import NewerInvitation
from parishkit.stewardship.jobs.delivery_resolution_models import DeliveryResolution
from parishkit.stewardship.jobs.mail_queue import read_queue
from parishkit.stewardship.jobs.scheduler import scheduler_session

from . import response_builders
from .auth_builders import google, signed_in, unguarded  # noqa: F401
from .campaign_builders import campaign_clock, close_campaign
from .task_logins import web_login
from .test_bulk_try_again_postgresql import apply, left_out, review
from .test_closed_mail_postgresql import page
from .test_delivery_reach_postgresql import correct
from .test_delivery_resolution_postgresql import resolve
from .test_family_closing_postgresql import ends_at
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    families,
    plan,
    prepare_all,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_mail_waits_postgresql import waits
from .test_outbox_boundaries_postgresql import control
from .test_recipient_suppressions_postgresql import refresh
from .test_reminder_again_postgresql import (
    MINUTE,
    emails,
    family_one,
    missing,
    newest_run,
    refused_invitation,
    send,
)
from .test_resume_waits_postgresql import answered, assert_email_page_refusal
from .test_setup_views_postgresql import post
from .test_stuck_mail_postgresql import administrator

pytestmark = pytest.mark.django_db(transaction=True)

OFFER = 'name="action" value="retry_failed"'


@pytest.fixture
def refused(families, google, monkeypatch):
    """Family 1's refused invitation, whose address is corrected since, before
    planning has run; with a signed-in Administrator's browser."""
    harness, path, provider, first, at = refused_invitation(families, monkeypatch)
    provider.refused = None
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
    correct(harness)

    def posted(path, **values):
        """Post a form as the page does."""
        with web_login():
            return post(browser, path, values)

    return SimpleNamespace(
        harness=harness,
        path=path,
        provider=provider,
        first=first,
        at=at,
        browser=browser,
        post=posted,
    )


def make_newer(item):
    """Planning makes the newer invitation, not sent yet."""
    with campaign_clock(item.at + MINUTE):
        plan()
        prepare_all(item.harness)
    first, second = emails("initial")
    assert first.pk == item.first.pk and second.state == "pending"
    return second


def tries():
    """How often the mail service was asked to take each of Family 1's own
    invitations, oldest first."""
    return [row.attempt for row in emails("initial")]


def boxes():
    """The emails that Send again covers now."""
    with web_login():
        return [row["id"] for row in delivery_bulk.candidates("retry_failed")]


def refuse_old(item):
    """The old invitation can't be sent again, and nothing changes."""
    before = DeliveryResolution.objects.count()
    with pytest.raises(NewerInvitation):
        resolve(item.harness, administrator(), emails("initial")[0], "retry_failed")
    assert DeliveryResolution.objects.count() == before


def test_the_old_one_is_refused_once_a_newer_one_is_made(refused):
    """Offered until planning runs, and nowhere afterwards: a page and a review
    from before are refused in words, and the page links the newer one."""
    item = refused
    first = item.first
    link = f"/admin/mail/sent/{first.pk}/"
    with campaign_clock(item.at + MINUTE):
        assert boxes() == [first.pk]
        assert OFFER in page(item.browser, link)
        reviewed = review(item.browser, first.pk, kind="retry_failed")
        assert reviewed.status_code == 200
    second = make_newer(item)
    with campaign_clock(item.at + MINUTE):
        assert boxes() == []
        chosen = review(item.browser, kind="retry_failed", scope="matching")
        assert chosen.status_code == 409
        result = apply(item.browser, reviewed)
        assert left_out(result) == {"newer_invitation": 1}
        counts = result.context["bulk_result"]
        assert (counts.total, counts.newly, counts.skipped) == (1, 0, 1)
        assert_email_page_refusal(
            answered(item, first, "retry_failed"),
            first,
            str(NEWER_INVITATION_TEXT),
            "newer_invitation",
        )
        refuse_old(item)
        shown = page(item.browser, link)
        assert OFFER not in shown and escape(str(NEWER_INVITATION_TEXT)) in shown
        assert 'aria-describedby="reason-retry-newer_invitation"' in shown
        made = f'href="/admin/mail/sent/{second.pk}/">open the new email</a>'
        assert made in shown
        # A pause doesn't promise that it can be sent again afterwards.
        control(item.harness.campaign, "pause")
        shown = page(item.browser, link)
        assert escape(str(NEWER_INVITATION_TEXT)) in shown
        assert "it can be sent again once mail is resumed" not in shown
        control(item.harness.campaign, "resume")
    for minutes in (2, 3, 4):
        send(item.harness, item.path, item.at + minutes * MINUTE)
    states = [row.state for row in emails("initial")]
    assert states == ["permanent_failure", "delivered"] and tries() == [1, 1]
    with campaign_clock(item.at + 5 * MINUTE):
        assert read_queue("production").total == 0
        assert boxes() == []
        refuse_old(item)
        assert escape(str(NEWER_INVITATION_TEXT)) in page(item.browser, link)


@pytest.mark.parametrize("became", ["refused", "address", "unsure", "cancelled"])
def test_the_family_still_gets_its_invitation_through_the_newer_one(refused, became):
    """The mail service refuses the newer one, or its address too, or its
    arrival is not sure, or the Family is missing when it goes. The old one stays
    refused each time, and the Family gets one invitation all the same."""
    item = refused
    harness, provider = item.harness, item.provider
    second = make_newer(item)
    key = str(second.semantic_key)
    status = {"refused": Status.PERMANENT, "unsure": Status.UNKNOWN}.get(became)
    if became == "address":
        provider.refused = key
    elif became == "cancelled":
        missing(harness)

    def on_call(_count):
        """Answer ``status`` to the newer one, and take every other email."""
        own = status is not None and str(provider.keys[-1]) == key
        provider.status = status if own else Status.ACCEPTED

    provider.on_call = on_call
    send(harness, item.path, item.at + 2 * MINUTE)
    provider.on_call, provider.status, provider.refused = None, Status.ACCEPTED, None
    second.refresh_from_db()
    expected = {"unsure": "delivery_unknown", "cancelled": "cancelled"}
    assert second.state == expected.get(became, "permanent_failure")
    with campaign_clock(item.at + 3 * MINUTE):
        refuse_old(item)
        shown = page(item.browser, f"/admin/mail/sent/{item.first.pk}/")
        assert OFFER not in shown
        # While the Family can't be emailed, the page says that instead.
        reachable = became in ("refused", "unsure")
        reason = "newer_invitation" if reachable else "family_unreachable"
        assert f'aria-describedby="reason-retry-{reason}"' in shown
        assert (escape(str(NEWER_INVITATION_TEXT)) in shown) == reachable
        made = f'href="/admin/mail/sent/{second.pk}/">open the new email</a>'
        # A cancelled one isn't linked: another goes out by itself.
        assert (made in shown) == (became != "cancelled")
        promised = "invitation goes out by itself soon after" in shown
        assert promised == (became == "cancelled")
        if became == "refused":
            assert boxes() == [second.pk]
            resolve(harness, administrator(), second, "retry_failed")
        elif became == "unsure":
            resolve(harness, administrator(), second, "resend")
        elif became == "address":
            data = response_builders.response_source()
            data.members[3]["emailAddress"] = "third@example.org"
            refresh(harness, data)
        else:
            correct(harness)
        assert family_one().email_deliverable
    for minutes in (3, 4, 5):
        send(harness, item.path, item.at + minutes * MINUTE)
    old, *newer = [row.state for row in emails("initial")]
    assert old == "permanent_failure" and newer.count("delivered") == 1
    assert newer[-1] == "delivered"
    later = {"address": [1, 1], "cancelled": [0, 1]}.get(became, [2])
    assert tries() == [1, *later]


def test_only_a_newer_one_of_the_same_production_send_counts(refused):
    """In Testing nothing changes, and an invitation of another schedule version
    is judged as before. The newer one itself never has a newer one."""
    second = make_newer(refused)
    first = emails("initial")[0]
    assert message_remade(first.pk) and not message_remade(second.pk)

    def changed(values, *ids):
        """What the rule says with ``values`` in these emails' occurrences."""
        rows = ScheduleOccurrence.objects.filter(outbox_id__in=ids)
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE stewardship_schedule_occurrence SET {values} WHERE id=ANY(%s)",
                [list(rows.values_list("pk", flat=True))],
            )
        return message_remade(first.pk)

    assert not changed("production_cycle=production_cycle+1", second.pk)
    assert changed("production_cycle=production_cycle+1", first.pk)
    testing = "mode='testing', routing='testing_override', production_cycle=0"
    assert not changed(testing, first.pk, second.pk)


def test_one_sent_again_first_keeps_a_newer_one_from_being_made(refused):
    """Sent again before planning runs, it takes the newer one's place, although
    the Family leaves and returns meanwhile: while it waits, and while it is not
    sure to have arrived. "Send it again?" then brings the one invitation."""
    item = refused
    harness = item.harness

    def leave_and_return(minutes):
        """A new reason to make the invitation again; planning makes none."""
        missing(harness)
        correct(harness)
        assert family_one().email_deliverable
        with campaign_clock(item.at + minutes * MINUTE):
            plan()
        (only,) = emails("initial")
        assert only.pk == item.first.pk
        return only

    with campaign_clock(item.at + MINUTE):
        resolve(harness, administrator(), item.first, "retry_failed")
    assert leave_and_return(1).state == "pending"
    item.provider.status = Status.UNKNOWN
    send(harness, item.path, item.at + 2 * MINUTE)
    item.provider.status = Status.ACCEPTED
    unsure = leave_and_return(3)
    assert unsure.state == "delivery_unknown"
    with campaign_clock(item.at + 4 * MINUTE):
        resolve(harness, administrator(), unsure, "resend")
        plan()
    for minutes in (4, 5):
        send(harness, item.path, item.at + minutes * MINUTE)
    (only,) = emails("initial")
    assert (only.state, tries()) == ("delivered", [3])


def lock_wanted():
    """Whether a session waits for the lock that planning and resending share."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' "
            "AND classid=%s AND objid=%s AND NOT granted)",
            WORK_ORDER_LOCK,
        )
        return cursor.fetchone()[0]


def meanwhile(monkeypatch, module, step, other):
    """Start ``other`` in a session of its own when ``module``'s ``step`` runs, and
    let ``step`` go on once ``other`` waits for the lock. Return the thread, and the
    list that takes what ``other`` raised."""
    real, raised = getattr(module, step), []

    def run():
        """Do ``other`` and keep its error for the test."""
        try:
            other()
        except Exception as error:  # noqa: BLE001
            raised.append(error)
        finally:
            connections.close_all()

    thread = Thread(target=run)

    def held(*args, **options):
        """The real step, with ``other`` waiting."""
        if thread.ident is None:
            thread.start()
            end = monotonic() + 30
            while not lock_wanted():
                assert thread.is_alive() and monotonic() < end, raised
                sleep(0.05)
        return real(*args, **options)

    monkeypatch.setattr(module, step, held)
    return thread, raised


def sweep():
    """One planning sweep, without a login's role: two at once can't make one."""
    with scheduler_session() as guard:
        FamilyScheduleProducer(uuid4())(guard)


def test_planning_waits_for_a_resend_and_then_makes_none(refused, monkeypatch):
    """Both at the same moment, the resend first: planning finds it waiting."""
    item = refused
    thread, raised = meanwhile(
        monkeypatch, delivery_resolution, "message_overtaken", sweep
    )
    with campaign_clock(item.at + MINUTE):
        resolve(item.harness, administrator(), item.first, "retry_failed")
        thread.join(60)
        assert not thread.is_alive() and not raised
    (only,) = emails("initial")
    assert only.state == "pending"
    send(item.harness, item.path, item.at + 2 * MINUTE)
    (only,) = emails("initial")
    assert (only.state, tries()) == ("delivered", [2])


def test_a_resend_waits_for_planning_and_is_then_refused(refused, monkeypatch):
    """Both at the same moment, planning first: the resend finds the newer one,
    though it was asked before that existed."""
    item = refused
    harness, actor = item.harness, administrator()

    def again():
        """Send the old one again, as the page's answer does."""
        delivery_resolution.resolve_delivery(
            harness.service.store,
            actor.pk,
            message_id=item.first.pk,
            command_id=uuid4(),
            expected_version=item.first.version,
            action="retry_failed",
            note="The address is corrected.",
            duplicate_acknowledged=False,
            general=harness.rings.general,
            public=harness.rings.public,
            public_origin="http://localhost:8000",
        )

    before = DeliveryResolution.objects.count()
    thread, raised = meanwhile(
        monkeypatch, family_schedule_planning, "prepare_recovery", again
    )
    with campaign_clock(item.at + MINUTE):
        sweep()
        thread.join(60)
        assert not thread.is_alive()
    assert [type(error) for error in raised] == [NewerInvitation]
    assert DeliveryResolution.objects.count() == before
    for minutes in (2, 3):
        send(harness, item.path, item.at + minutes * MINUTE)
    states = [row.state for row in emails("initial")]
    assert states == ["permanent_failure", "delivered"] and tries() == [1, 1]


def test_without_the_rule_an_old_one_waits_until_the_close(refused, monkeypatch):
    """Why the rule is there: with the check left out, the old one waits beside the
    newer one, which is delivered, also through a pause and resume, reaches nobody,
    and is cancelled only after the close. A newer one that is cancelled instead is
    not tried here."""
    item = refused
    make_newer(item)
    with monkeypatch.context() as patch, campaign_clock(item.at + MINUTE):
        patch.setattr(delivery_resolution, "message_remade", lambda message_id: False)
        resolve(item.harness, administrator(), item.first, "retry_failed")
    for minutes in (1, 2, 3):
        send(item.harness, item.path, item.at + minutes * MINUTE)

    def held():
        """It alone still waits, though the mail worker took it up, and the
        Family has the newer one."""
        states = [row.state for row in emails("initial")]
        assert states == ["pending", "delivered"] and tries() == [1, 1]
        assert read_queue("production").total == 1
        run = newest_run(item.first)
        assert (run.retry_sequence, run.state) == (1, "retry_wait")

    with campaign_clock(item.at + 4 * MINUTE):
        held()
        control(item.harness.campaign, "pause")
    send(item.harness, item.path, item.at + 5 * MINUTE)
    with campaign_clock(item.at + 6 * MINUTE):
        control(item.harness.campaign, "resume")
    send(item.harness, item.path, item.at + 7 * MINUTE)
    with campaign_clock(item.at + 8 * MINUTE):
        held()
        assert waits(item.first) is None
    end = ends_at(item.harness)
    close_campaign(item.harness.campaign, uuid4())
    send(item.harness, item.path, end + MINUTE)
    old, newer = emails("initial")
    assert (old.state, old.reason) == ("cancelled", "campaign_closed")
    assert newer.state == "delivered" and tries() == [1, 1]
