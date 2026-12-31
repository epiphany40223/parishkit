"""A refused invitation leaves Needs attention while a newer one looks after its
Family, and in no other case (#4456).

The mail service refuses Family 1's invitation, its address is corrected, and the
real planner makes a new one, whose fate each test decides. The cases are those of
the admin-portal spec's table, "Invitations made again". Sent mail's list, its count
and Finish the campaign are read as the web login reads them.
"""

# ruff: noqa: F811 -- pytest resolves the imported fixtures by name.

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection
from django.db.models import F
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.schedule_models import (
    RestoreDeliveryHold,
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.delivery_metadata import by_mode
from parishkit.stewardship.jobs.family_mail_dispatch import begin_submission
from parishkit.stewardship.jobs.outbox_models import OutboxMessage

from .auth_builders import google, unguarded  # noqa: F401
from .campaign_builders import campaign_clock, close_campaign
from .family_mail_builders import claim
from .plan_work import analyze_all, assert_linear_plan
from .task_logins import task_login, web_login
from .test_address_retry_ends_postgresql import text_changes
from .test_bulk_try_again_postgresql import review
from .test_closed_mail_postgresql import page
from .test_delivery_reach_postgresql import correct
from .test_delivery_resolution_postgresql import resolve
from .test_family_closing_postgresql import ends_at
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    families,
    plan,
    prepare_all,
    send_all,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import stop
from .test_finish_campaign_postgresql import URL as FINISH
from .test_finish_campaign_postgresql import media, rows  # noqa: F401
from .test_later_reminder_postgresql import copy_rows
from .test_outbox_boundaries_postgresql import control
from .test_reminder_again_postgresql import MINUTE, emails, family_one, missing, send
from .test_resend_beside_postgresql import make_newer, refused  # noqa: F401
from .test_send_rest_after_reminder_postgresql import send_rest
from .test_stuck_mail_postgresql import administrator, end_run

pytestmark = pytest.mark.django_db(transaction=True)

SENT_MAIL = reverse("admin:deliveries")
NEEDS_ATTENTION = f"{SENT_MAIL}?state=needs_attention&mode=production"
FAILED = f"{SENT_MAIL}?state=permanent_failure&mode=production"
STAYS = "It stays Failed, and under Needs attention on Sent mail."


def shown(item, path):
    """The emails that Sent mail lists at ``path``."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response = item.browser.get(path)
        assert response.status_code == 200
        return {row["id"] for row in response.context["table"].rows}


def attention(item):
    """Needs attention's emails: its count agrees, and the old one is always under
    Failed."""
    found = shown(item, NEEDS_ATTENTION)
    with web_login():
        assert dict(by_mode("needs_attention")).get("production", 0) == len(found)
    assert item.first.pk in shown(item, FAILED)
    return found


def newest():
    """The newest invitation, read afresh."""
    return emails("initial")[-1]


def answer_newer(item, status):
    """The mail service answers ``status`` to the newer invitation."""
    item.provider.status = status
    send(item.harness, item.path, item.at + 2 * MINUTE)
    item.provider.status = Status.ACCEPTED
    return newest()


def test_it_leaves_once_the_newer_one_is_on_its_way(refused):
    """It stays until the newer one is prepared, and is gone while that waits, also
    in a pause, is handed over and is delivered. Its page's note says so."""
    item = refused
    old = {item.first.pk}
    link = f"/admin/mail/sent/{item.first.pk}/"
    with campaign_clock(item.at + MINUTE):
        assert attention(item) == old
        assert STAYS in page(item.browser, link)
        # Planned, but with no email yet, as when its preparation fails.
        plan()
        assert len(emails("initial")) == 1
        assert attention(item) == old
    second = make_newer(item)
    with campaign_clock(item.at + MINUTE):
        assert attention(item) == set()
        text = page(item.browser, link)
        assert "It stays Failed." in text and STAYS not in text
        control(item.harness.campaign, "pause")
        assert attention(item) == set()
        control(item.harness.campaign, "resume")
    assert answer_newer(item, Status.ACCEPTED).state == "delivered"
    with campaign_clock(item.at + 3 * MINUTE):
        assert attention(item) == set()
        missing(item.harness)
        assert attention(item) == set()
    assert second.pk == newest().pk


def test_it_leaves_while_the_newer_one_is_handed_over(refused):
    """Being sent, before the mail service has answered."""
    second = make_newer(refused)
    with campaign_clock(refused.at + MINUTE):
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            run = claim(second)
            begin_submission(
                second.pk,
                run.claim,
                private=refused.harness.rings.private,
                public_origin="http://localhost:8000",
            )
        assert newest().state == "submitting"
        assert attention(refused) == set()


@pytest.mark.parametrize("status", [Status.PERMANENT, Status.UNKNOWN])
def test_only_the_newer_one_is_listed_when_it_needs_somebody(refused, status):
    """Failed or Not sure it arrived, the newer one is listed in its place, and
    Select all matching covers what can be sent again."""
    make_newer(refused)
    second = answer_newer(refused, status)
    with campaign_clock(refused.at + 3 * MINUTE):
        assert attention(refused) == {second.pk}
        matched = review(
            refused.browser,
            kind="retry_failed",
            scope="matching",
            state="needs_attention",
            mode="production",
        )
        if status == Status.PERMANENT:
            assert matched.context["review"]["count"] == 1
        else:
            assert matched.status_code == 409


def test_it_is_back_once_the_newer_one_is_recorded_as_not_sent(refused):
    """That takes the newer one off the list, and the Family has no invitation; a
    note changes nothing, and Send it again takes the old one off again."""
    make_newer(refused)
    answer_newer(refused, Status.UNKNOWN)
    with campaign_clock(refused.at + 3 * MINUTE):
        resolve(refused.harness, administrator(), newest(), "confirm_unsent")
        assert newest().state == "permanent_failure"
        assert attention(refused) == {refused.first.pk}
        resolve(refused.harness, administrator(), newest(), "note")
        assert attention(refused) == {refused.first.pk}
        resolve(refused.harness, administrator(), newest(), "retry_failed")
        assert newest().state == "pending"
        assert attention(refused) == set()


def test_a_newer_one_that_failed_before_it_was_sent_is_listed_instead(refused):
    """Failed (before it was sent) is on the list itself, whatever its Family."""
    second = make_newer(refused)
    with campaign_clock(refused.at + MINUTE):
        end_run(second.pk)
        assert attention(refused) == {second.pk}
        missing(refused.harness)
        assert attention(refused) == {second.pk}


def test_it_stays_while_the_family_cannot_be_emailed(refused):
    """The Family is gone before the newer one goes, which is then cancelled: the
    old one is listed from that moment until a third one is made."""
    item = refused
    make_newer(item)
    missing(item.harness)
    old = {item.first.pk}
    with campaign_clock(item.at + MINUTE):
        assert newest().state == "pending" and attention(item) == old
    send(item.harness, item.path, item.at + 2 * MINUTE)
    with campaign_clock(item.at + 3 * MINUTE):
        assert newest().state == "cancelled" and attention(item) == old
        assert STAYS in page(item.browser, f"/admin/mail/sent/{item.first.pk}/")
    correct(item.harness)
    with campaign_clock(item.at + 3 * MINUTE):
        assert attention(item) == old
    send(item.harness, item.path, item.at + 4 * MINUTE)
    states = [row.state for row in emails("initial")]
    assert states == ["permanent_failure", "cancelled", "delivered"]
    with campaign_clock(item.at + 5 * MINUTE):
        assert attention(item) == set()


def test_it_leaves_while_the_newer_one_waits_for_a_retry(refused):
    """The mail service refused the newer one for now: it is tried again by itself."""
    make_newer(refused)
    refused.provider.status = Status.TRANSIENT
    with campaign_clock(refused.at + 2 * MINUTE):
        send_all(refused.harness, refused.path)
        assert newest().state == "retry_wait"
        assert attention(refused) == set()


def test_of_two_failed_ones_the_newer_is_listed_when_a_third_is_cancelled(refused):
    """One line for the Family, never none: the third takes both off while it can
    go, and the second is back once it can't."""
    item = refused
    make_newer(item)
    second = answer_newer(item, Status.PERMANENT)
    missing(item.harness)
    correct(item.harness)
    with campaign_clock(item.at + 3 * MINUTE):
        assert attention(item) == {second.pk}
        plan()
        prepare_all(item.harness)
        assert len(emails("initial")) == 3
        assert attention(item) == set()
    missing(item.harness)
    send(item.harness, item.path, item.at + 4 * MINUTE)
    with campaign_clock(item.at + 5 * MINUTE):
        assert newest().state == "cancelled"
        assert attention(item) == {second.pk}


@pytest.mark.parametrize("how", ["text before", "text after", "send to the rest"])
def test_an_invitation_delivered_in_a_new_version_counts(refused, how):
    """The text is changed before or after planning made the newer one, or its send
    is stopped and sent to the rest: planning makes the invitation in a new version
    of the schedule. The old one stays until that is delivered."""
    item, old = refused, {refused.first.pk}
    before = ScheduleDefinition.objects.select_related("current_revision").get(
        kind="initial"
    )
    if how != "text before":
        make_newer(item)
    changed = item.at + timedelta(hours=1)
    with campaign_clock(changed):
        if how == "send to the rest":
            stop(item.harness.campaign)
            send_rest(item.browser, item.harness)
        else:
            text_changes(SimpleNamespace(harness=item.harness, definition=before))
        assert attention(item) == old
    for minutes in (1, 2):
        send(item.harness, item.path, changed + minutes * MINUTE)
    last = newest()
    assert last.state == "delivered"
    row = ScheduleOccurrence.objects.get(outbox_id=last.pk)
    assert row.revision_id != before.current_revision_id
    with campaign_clock(changed + 3 * MINUTE):
        assert attention(item) == set()
        text = page(item.browser, f"/admin/mail/sent/{item.first.pk}/")
        assert STAYS not in text
        # Not an invitation delivered in another Production cycle.
        with unguarded():
            ScheduleOccurrence.objects.filter(pk=row.pk).update(
                production_cycle=F("production_cycle") + 1
            )
        assert attention(item) == old


def test_it_stays_when_the_send_is_stopped(refused):
    """A stop cancels the newer one at once. One that was being handed over then, and
    was refused for now, waits until it is looked at, but doesn't go either."""
    row = OutboxMessage.objects.filter(pk=make_newer(refused).pk)
    waiting = row.values().get()
    del waiting["id"]
    old = {refused.first.pk}
    with campaign_clock(refused.at + MINUTE):
        assert attention(refused) == set()
        stop(refused.harness.campaign)
        assert newest().state == "cancelled" and attention(refused) == old
        with unguarded():
            row.update(**waiting)
        assert newest().state == "pending" and attention(refused) == old


@pytest.mark.parametrize("state", ["unreviewed", "assumed_delivered"])
def test_it_stays_while_a_restore_holds_the_newer_one(refused, state):
    """Nobody has decided yet, or the invitation counts as sent: it doesn't go."""
    second = make_newer(refused)
    row = ScheduleOccurrence.objects.get(outbox_id=second.pk)
    with campaign_clock(refused.at + MINUTE):
        assert attention(refused) == set()
        with unguarded():
            RestoreDeliveryHold.objects.create(
                restore_id=uuid4(),
                definition_id=row.definition_id,
                mode=row.mode,
                target=row.target,
                slot=row.slot,
                backup_at=row.due_at,
                window_start=row.due_at,
                window_end=row.due_at,
                discovery="inventory",
                state=state,
                actor_id=uuid4(),
                correlation_id=uuid4(),
            )
        assert attention(refused) == {refused.first.pk}


def finish_count(item):
    """What Finish the campaign counts, which must be what its link lists."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response = item.browser.get(FINISH)
    assert response.status_code == 200
    [(url, (_label, count))] = rows(response.content)["uncertain"].links.items()
    assert url == NEEDS_ATTENTION and count == len(attention(item))
    return count


@pytest.mark.parametrize("delivered", [True, False])
def test_finish_the_campaign_counts_it_only_if_nothing_newer_went(refused, delivered):
    """The campaign is over. A newer one still waiting won't go out any more, so
    the old one is back; a delivered one keeps it off."""
    item = refused
    make_newer(item)
    if delivered:
        assert answer_newer(item, Status.ACCEPTED).state == "delivered"
    old = set() if delivered else {item.first.pk}
    end = ends_at(item.harness)
    with campaign_clock(end - MINUTE):
        assert attention(item) == set()
    with campaign_clock(end):
        assert attention(item) == old
    close_campaign(item.harness.campaign, uuid4())
    with campaign_clock(end + timedelta(hours=1)):
        assert finish_count(item) == len(old)


def test_only_a_newer_one_of_the_same_live_production_send_counts(refused):
    """Not one that still waits for a schedule removed since, nor of
    another Production cycle, nor in Testing."""
    second = make_newer(refused)
    old = {refused.first.pk}
    occurrences = ScheduleOccurrence.objects.filter(
        outbox_id__in=[refused.first.pk, second.pk]
    )
    invitation = ScheduleDefinition.objects.filter(kind="initial")
    revision = invitation.get().current_revision_id
    with campaign_clock(refused.at + MINUTE):
        assert attention(refused) == set()
        with unguarded():
            invitation.update(current_revision=None, removed_at=refused.at)
        assert attention(refused) == old
        with unguarded():
            invitation.update(current_revision=revision, removed_at=None)
        assert attention(refused) == set()
        with unguarded():
            occurrences.filter(outbox_id=second.pk).update(
                production_cycle=F("production_cycle") + 1
            )
        assert attention(refused) == old
        with unguarded():
            occurrences.update(
                mode="testing", routing="testing_override", production_cycle=0
            )
        assert attention(refused) == old


def test_the_list_stays_cheap_for_many_families(refused):
    """900 more Families with a refused invitation, of whom half have the newer one
    delivered: the count reads a few rows for each, and the page runs as many
    statements as with one Family."""
    item, many = refused, 900
    make_newer(item)
    second = answer_newer(item, Status.ACCEPTED)

    def statements():
        """How many statements the list runs."""
        with CaptureQueriesContext(connection) as queries:
            assert item.browser.get(NEEDS_ATTENTION).status_code == 200
        return len(queries)

    with campaign_clock(item.at + 3 * MINUTE):
        statements()
        before = statements()
        copy_rows(
            FamilyCampaign,
            family_one().pk,
            many,
            id="md5('f'||n)::uuid",
            family_duid="100000+n",
        )
        for name, message, count in (("a", item.first, many), ("b", second, many // 2)):
            occurrence = ScheduleOccurrence.objects.get(outbox_id=message.pk)
            copy_rows(
                ScheduleOccurrence,
                occurrence.pk,
                count,
                id=f"md5('o{name}'||n)::uuid",
                occurrence_key=f"md5('k{name}'||n)",
                outbox_id=f"md5('m{name}'||n)::uuid",
                target="'family:'||md5('f'||n)::uuid",
            )
            copy_rows(
                OutboxMessage,
                message.pk,
                count,
                id=f"md5('m{name}'||n)::uuid",
                semantic_key=f"md5('o{name}'||n)::uuid",
                task_id=f"md5('t{name}'||n)::uuid",
                family_id="md5('f'||n)::uuid",
            )
        analyze_all()
        assert dict(by_mode("needs_attention")) == {"production": many - many // 2}
        # A few more for the names of the listed Families, never one for each.
        assert statements() <= before + 5
        sql, params = by_mode("needs_attention").query.sql_with_params()
        assert_linear_plan(sql, params, many, per_row=40)
