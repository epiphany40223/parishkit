"""A reminder whose Family was missing, or had no address, when it went (#4056).

A Production campaign sends its invitation to every Family. A ParishSoft
refresh then lacks Family 1, or an Administrator sets its only address aside,
while a reminder is due, so its email is cancelled. Once the Family can be
emailed again, planning makes that reminder once more, unless it answered, a
later reminder replaces it, or another rule says no; whenever that is in doubt,
no email goes. Every step runs under the real restricted logins with a fake
provider, and each refusal is asked of the database's own guard too.
"""

from datetime import timedelta
from threading import Barrier, Thread
from uuid import uuid4

import pytest
from django.db import (
    DatabaseError,
    IntegrityError,
    connection,
    connections,
    transaction,
)

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.credential_models import (
    FamilyCampaign,
    FamilyEligibilityChange,
)
from parishkit.stewardship.campaigns.restore_review import (
    held_emails,
    holds_needed,
    release_review,
    review_state,
    settle_held_email,
)
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import (
    RestoreDeliveryHold,
    ScheduleDefinition,
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.schedule_production import (
    FamilyScheduleProducer,
)
from parishkit.stewardship.campaigns.schedules import occurrence_key
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import family_mail_delivery_tasks
from parishkit.stewardship.jobs.delivery_metadata import FIELDS
from parishkit.stewardship.jobs.delivery_reach import cancelled_next, failed_next
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.scheduler import SchedulerBusy, scheduler_session
from parishkit.stewardship.jobs.send_progress import count_send

from ..content_factory import content
from . import response_builders
from .auth_builders import auth_service, google, signed_in, unguarded  # noqa: F401
from .campaign_builders import (
    campaign_clock,
    change,
    complete_empty_catchup,
    end_request,
)
from .earlier_guards import FILES
from .response_builders import activate_response_service
from .task_logins import task_login
from .test_delivery_reach_postgresql import CORRECTED, clear, correct, report
from .test_delivery_resolution_postgresql import resolve
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    EXTRA,
    Provider,
    due,
    families,
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_prepare_ahead_postgresql import (  # noqa: F401
    INSIDE,
    add_reminder,
    invite,
    invited,
    reminders,
)
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_rest_postgresql import stamp_deliveries
from .test_family_send_stop_postgresql import retry_now, stop
from .test_live_end_date_postgresql import installed
from .test_outbox_boundaries_postgresql import control
from .test_policy_postgresql import user
from .test_recipient_suppressions_postgresql import refresh
from .test_reminder_workgroup_postgresql import NAME, record, set_workgroup
from .test_restore_review_postgresql import as_web, begin, held, list_held_emails_for
from .test_send_rest_after_reminder_postgresql import add_second_reminder, send_rest

pytestmark = pytest.mark.django_db(transaction=True)

MINUTE = timedelta(minutes=1)


def family_one():
    """Family 1 of the current campaign, read afresh."""
    return FamilyCampaign.objects.get(family_duid=1)


def missing(harness, *duids):
    """A refresh whose answer lacks these Families, Family 1 by default."""
    data = response_builders.response_source()
    for duid in duids or (1,):
        del data.families[duid]
        for member in [
            key for key, row in data.members.items() if row["familyDUID"] == duid
        ]:
            del data.members[member]
            data.member_contactinfos.pop(member, None)
    # The corpus's rosters and lists name Members who are gone now.
    data.ministry_type_memberships.clear()
    refresh(harness, data)


def back(harness):
    """The next refresh has every Family again."""
    refresh(harness, response_builders.response_source())
    assert family_one().email_deliverable


def send(harness, path, at):
    """One scheduler sweep, preparation and send at ``at``. An email that the
    bulk send leaves, since it may no longer go, is then tried on its own, as
    the next hint does: that path cancels it."""
    with campaign_clock(at):
        plan()
        prepare_all(harness)
        send_all(harness, path)
        left = list(OutboxMessage.objects.filter(state__in=("pending", "retry_wait")))
        retry_now(left)
        for message in left:
            single(harness, path, newest_run(message).pk)


def newest_run(message):
    """The task run that sends this email now: its first one, or the one that
    sending it again added."""
    runs = TaskRun.objects.filter(root_id=message.task_id)
    return runs.latest("retry_sequence")


def emails(purpose="reminder"):
    """Family 1's emails of this kind, oldest first."""
    return list(
        OutboxMessage.objects.filter(purpose=purpose, family=family_one()).order_by(
            "created_at"
        )
    )


def read(message, principal):
    """The page's answer, under the web login's exact grants."""
    with task_login(ServiceRole.WEB, exact=True):
        row = OutboxMessage.objects.values(*FIELDS).get(pk=message.pk)
        return cancelled_next(row, principal.pk)


@pytest.fixture
def skipped(invited):  # noqa: F811
    """The reminder went to every Family but Family 1, whose prepared email was
    cancelled because it was missing: harness, key path, provider, the
    reminder's due time and that email."""
    harness, path, provider, due_at = invited
    with campaign_clock(due_at):
        plan()
        prepare_all(harness)
    missing(harness)
    send(harness, path, due_at)
    (email,) = emails()
    assert email.state == "cancelled" and email.attempt == 0
    row = reminders().get(outbox_id=email.pk)
    assert (row.state, row.reason) == ("skipped", "family_ineligible")
    return harness, path, provider, due_at, email


def test_the_page_says_why_and_what_comes_next(skipped, google):  # noqa: F811
    """While the Family is missing, the page never says that nothing is left
    to do, and says what to check."""
    harness, _path, _provider, due_at, email = skipped
    principal = user("admin@example.org")
    with campaign_clock(due_at + MINUTE):
        answer = read(email, principal)
        assert answer["reason"] == "family_ineligible"
        assert not answer["active"] and not answer["needs_code"]
        browser, _ = signed_in()
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = browser.get(f"/admin/mail/sent/{email.pk}/")
    assert page.status_code == 200
    text = page.content.decode()
    assert 'id="cancelled-why"' in text and "nothing is left to do" not in text
    assert "check its record and email address in ParishSoft" in text


def test_a_cancelled_invitation_names_the_new_one(families, monkeypatch):  # noqa: F811
    """The invitation is made again by itself once the Family is back, as
    before; the page says so before, and links the new email after."""
    harness, path = families
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    principal = user("admin@example.org")
    at = due()
    with campaign_clock(at):
        plan()
        prepare_all(harness)
    missing(harness)
    send(harness, path, at)
    (first,) = emails("initial")
    with campaign_clock(at + MINUTE):
        assert read(first, principal)["state"] == "invitation"
    back(harness)
    send(harness, path, at + MINUTE)
    first, second = emails("initial")
    assert (first.state, second.state) == ("cancelled", "delivered")
    with campaign_clock(at + MINUTE):
        answer = read(first, principal)
    assert (answer["state"], answer["message"]) == ("again", second.pk)


class Refusing(Provider):
    """A mail service that refuses the addresses of one email for good, or with
    ``whole`` the email itself, which names no address."""

    refused = None
    whole = False

    def __call__(self, *args, **options):
        """Refuse the email ``refused`` names; take every other one."""
        result = super().__call__(*args, **options)
        if str(self.keys[-1]) != self.refused:
            return result
        count = result.recipient_count
        addresses = () if self.whole else tuple(range(count))
        return FamilyDeliveryResult(Status.PERMANENT, count, permanent=addresses)


def refused_invitation(families, monkeypatch, *, whole=False):  # noqa: F811
    """Production, where the mail service refused Family 1's invitation."""
    harness, path = families
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    provider = Refusing()
    provider.whole = whole
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    at = due()
    with campaign_clock(at):
        plan()
        prepare_all(harness)
        (first,) = emails("initial")
        provider.refused = str(first.semantic_key)
    send(harness, path, at)
    first.refresh_from_db()
    assert first.state == "permanent_failure"
    return harness, path, provider, first, at


def test_a_refused_invitation_says_that_a_correction_brings_a_new_one(
    families,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """#4451: the page of an invitation refused for good promises a new one,
    and planning makes it once the address is corrected: held while mail is
    paused, then sent once. The page says so after the correction too, before
    planning and under a pause, and links the new one from then on."""
    harness, path, provider, first, at = refused_invitation(families, monkeypatch)
    principal = user("admin@example.org")

    def read_failed(message):
        """The page's answer, under the web login's exact grants."""
        with task_login(ServiceRole.WEB, exact=True):
            row = OutboxMessage.objects.values(*FIELDS).get(pk=message.pk)
            return failed_next(row, principal.pk)

    def opened():
        """What the refused invitation's page says comes next, and the page."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = browser.get(f"/admin/mail/sent/{first.pk}/")
        assert page.status_code == 200
        text = page.content.decode()
        return text.partition('id="failed-next"')[2].partition("</p>")[0], text

    assert not family_one().email_deliverable
    with campaign_clock(at + MINUTE):
        answer = read_failed(first)
        assert (answer["state"], answer["paused"]) == ("invitation", False)
        assert answer["active"] and answer["needs_code"]
        browser, _ = signed_in()
        said, text = opened()
        assert "soon after the Family has a working address." in said
        assert "its addresses were refused or bounced" in text
    correct(harness)
    waits = "Campaign email is paused, so it waits until mail is resumed."
    with campaign_clock(at + MINUTE):
        # Corrected, and planning has not run yet.
        assert len(emails("initial")) == 1
        said, _ = opened()
        assert "goes out by itself soon, before any reminder." in said
        assert waits not in said and "Give the Family its code" not in said
        control(harness.campaign, "pause")
        said, _ = opened()
        assert "goes out by itself soon, before any reminder." in said
        assert waits in said
    before = len(provider.calls)
    send(harness, path, at + MINUTE)
    assert len(provider.calls) == before
    with campaign_clock(at + MINUTE):
        control(harness.campaign, "resume")
    for minutes in (2, 3):
        send(harness, path, at + minutes * MINUTE)
    first, second = emails("initial")
    assert (first.state, second.state) == ("permanent_failure", "delivered")
    assert len(provider.calls) == before + 1
    assert second.render.routed_recipients == [CORRECTED]
    with campaign_clock(at + 3 * MINUTE):
        answer = read_failed(first)
        said, _ = opened()
    assert (answer["state"], answer["message"]) == ("again", second.pk)
    assert f'href="/admin/mail/sent/{second.pk}/">open the new email</a>' in said


def test_a_family_that_could_be_emailed_all_along_is_promised_nothing(
    families,  # noqa: F811
    monkeypatch,
):
    """#4451: the mail service refused the email itself, so no address is set
    aside. Planning makes no new invitation, and the page promises none."""
    harness, path, _provider, first, at = refused_invitation(
        families, monkeypatch, whole=True
    )
    principal = user("admin@example.org")
    assert family_one().email_deliverable
    send(harness, path, at + MINUTE)
    assert len(emails("initial")) == 1
    with campaign_clock(at + MINUTE), task_login(ServiceRole.WEB, exact=True):
        row = OutboxMessage.objects.values(*FIELDS).get(pk=first.pk)
        assert failed_next(row, principal.pk) is None


def test_sending_it_again_beside_the_promise_brings_one_invitation(
    families,  # noqa: F811
    monkeypatch,
):
    """#4451: "Send it again?" may be offered beside the promise of a new
    invitation, whose place the resent one takes. Once the new one is made, it is
    refused (test_resend_beside_postgresql.py)."""
    harness, path, provider, first, at = refused_invitation(families, monkeypatch)
    principal = user("admin@example.org")
    correct(harness)
    provider.refused = None
    before = len(provider.calls)
    with campaign_clock(at + MINUTE):
        resolve(harness, principal, first, "retry_failed")
    for minutes in (1, 2, 3):
        send(harness, path, at + minutes * MINUTE)
    (only,) = emails("initial")
    assert only.state == "delivered"
    assert len(provider.calls) == before + 1


HOUR = timedelta(hours=1)


def rows():
    """Family 1's reminder occurrences, oldest first."""
    return list(
        reminders().filter(target=f"family:{family_one().pk}").order_by("created_at")
    )


def forge(row):
    """Insert the row that a recovery of ``row`` would, then take it back: what
    the database's own guard says, whatever planning would have done."""
    version = (
        FamilyEligibilityChange.objects.filter(
            family=family_one(), email_deliverable=True
        )
        .latest("family_version")
        .family_version
    )
    with transaction.atomic():
        ScheduleOccurrence.objects.create(
            definition_id=row.definition_id,
            revision_id=row.revision_id,
            mode=row.mode,
            routing=row.routing,
            target=row.target,
            slot=row.slot,
            due_at=row.due_at,
            recovery_generation=version,
            production_cycle=row.production_cycle,
            occurrence_key=occurrence_key(
                row.revision_id,
                row.mode,
                row.target,
                row.slot,
                recovery_generation=version,
                production_cycle=row.production_cycle,
            ),
            actor_id=uuid4(),
            correlation_id=uuid4(),
        )
        transaction.set_rollback(True)


def figures(harness):
    """The Family send panel's counts of the reminder."""
    harness.campaign.refresh_from_db()
    definition = ScheduleDefinition.objects.get(kind="reminder")
    return count_send(
        harness.campaign.pk,
        definition.pk,
        definition.current_revision_id,
        "reminder",
        "production",
        harness.campaign.production_cycle,
        _now(),
    )


def test_it_goes_once_when_the_family_is_back(skipped):
    """One more email, sent once; the page and the figures follow it, and later
    absences and returns bring nothing more."""
    harness, path, provider, due_at, first = skipped
    principal = user("admin@example.org")
    before = len(provider.calls)
    with campaign_clock(due_at + MINUTE):
        plan()
        assert len(rows()) == 1, "nothing while the Family is missing"
        assert (figures(harness).sent, figures(harness).unreachable) == (EXTRA, 1)
        assert read(first, principal)["state"] == "due"
    back(harness)
    with campaign_clock(due_at + HOUR):
        forge(rows()[0])
        assert read(first, principal)["state"] == "due"
        plan()
        again = rows()[1]
        assert again.recovery_generation > 0 and again.due_at == due_at
        counts = figures(harness)
        assert (counts.remaining, counts.unreachable) == (1, 0)
        assert read(first, principal)["state"] == "again"
    send(harness, path, due_at + HOUR)
    _, second = emails()
    assert second.state == "delivered"
    with campaign_clock(due_at + HOUR):
        assert figures(harness).sent == EXTRA + 1
        answer = read(first, principal)
        assert (answer["state"], answer["message"]) == ("again", second.pk)
    for hours in (2, 3):
        missing(harness)
        back(harness)
        send(harness, path, due_at + hours * HOUR)
    assert len(rows()) == len(emails()) == 2
    assert len(provider.calls) == before + 1
    with campaign_clock(due_at + 3 * HOUR), pytest.raises(IntegrityError):
        forge(rows()[0])


def test_missing_again_before_it_goes(skipped):
    """Made again, then cancelled again as it went: the next return makes it
    once more, and only that one is sent."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    back(harness)
    with campaign_clock(due_at + HOUR):
        plan()
        prepare_all(harness)
    missing(harness)
    send(harness, path, due_at + HOUR)
    assert [message.state for message in emails()] == ["cancelled"] * 2
    assert len(provider.calls) == before
    back(harness)
    send(harness, path, due_at + 2 * HOUR)
    send(harness, path, due_at + 3 * HOUR)
    assert [message.state for message in emails()] == ["cancelled"] * 2 + ["delivered"]
    assert len(provider.calls) == before + 1


def test_an_address_set_aside_then_cleared(invited):  # noqa: F811
    """Skipped before any email was made, since no address could get one."""
    harness, path, provider, due_at = invited
    principal = user("admin@example.org")
    refusal = report(harness, principal, emails("initial")[0].pk)
    before = len(provider.calls)
    send(harness, path, due_at)
    assert [(row.state, row.reason) for row in rows()] == [
        ("skipped", "no_deliverable_recipient")
    ]
    assert not emails() and len(provider.calls) == before + EXTRA
    clear(harness, principal, refusal)
    for hours in (1, 2):
        send(harness, path, due_at + hours * HOUR)
    assert [message.state for message in emails()] == ["delivered"]
    assert len(provider.calls) == before + EXTRA + 1


def test_a_return_before_its_time_waits_for_it(invited):  # noqa: F811
    """Skipped in the two hours before, back before the time: nothing goes
    early, and one goes at the time."""
    harness, path, _provider, due_at = invited
    principal = user("admin@example.org")
    refusal = report(harness, principal, emails("initial")[0].pk)
    with campaign_clock(due_at - INSIDE):
        plan()
        assert rows()[0].state == "skipped"
    clear(harness, principal, refusal)
    with campaign_clock(due_at - HOUR):
        plan()
        assert len(rows()) == 1
        with pytest.raises(IntegrityError, match="new deliverability"):
            forge(rows()[0])
    send(harness, path, due_at)
    assert [message.state for message in emails()] == ["delivered"]


def answered(harness):
    """The Family answered while it was missing."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_family_campaign SET effective_submission_id=%s "
            "WHERE id=%s",
            [uuid4(), family_one().pk],
        )


def invited_late(harness):
    """The invitation reached the Family after the reminder's time."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_schedule_fulfillment SET created_at=%s WHERE target=%s",
            [rows()[0].due_at + MINUTE, f"family:{family_one().pk}"],
        )


def other_reason(harness):
    """The reminder was skipped for a reason of its own."""
    with unguarded():
        ScheduleOccurrence.objects.filter(pk=rows()[0].pk).update(
            reason="family_responded"
        )


def restored(harness):
    """A restore holds the reminder undecided."""
    row = rows()[0]
    with unguarded():
        RestoreDeliveryHold.objects.create(
            restore_id=uuid4(),
            definition_id=row.definition_id,
            mode=row.mode,
            target=row.target,
            slot="once",
            backup_at=row.due_at,
            window_start=row.due_at,
            window_end=row.due_at,
            discovery="inventory",
            actor_id=uuid4(),
            correlation_id=uuid4(),
        )


@pytest.mark.parametrize("rule", [answered, invited_late, other_reason, restored])
def test_neither_planning_nor_the_database_makes_it_again(skipped, rule):
    """Each rule alone keeps the reminder from coming back."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    back(harness)
    with campaign_clock(due_at + HOUR):
        forge(rows()[0])
    rule(harness)
    with campaign_clock(due_at + HOUR), pytest.raises(IntegrityError, match="new"):
        forge(rows()[0])
    send(harness, path, due_at + HOUR)
    assert len(rows()) == len(emails()) == 1
    assert len(provider.calls) == before


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (Status.ACCEPTED, "delivered"),
        (Status.UNKNOWN, "delivery_unknown"),
        (Status.PERMANENT, "permanent_failure"),
    ],
)
def test_a_reminder_that_was_tried_never_comes_back(
    invited,  # noqa: F811
    status,
    state,
):
    """Sent, not sure it arrived, or refused: an absence and a return afterwards
    bring nothing. Only Family 1 gets that answer: an uncertain one ends its
    batch, and which Families are still to send then depends on the order."""
    harness, path, provider, due_at = invited
    with campaign_clock(due_at):
        plan()
        prepare_all(harness)
        mine = str(rows()[0].pk)

        def answer(_calls):
            """The mail service's answer to the email it was just given."""
            own = str(provider.keys[-1]) == mine
            provider.status = status if own else Status.ACCEPTED

        provider.on_call = answer
        send_all(harness, path)
    (email,) = emails()
    assert (email.state, email.attempt) == (state, 1)
    missing(harness)
    back(harness)
    with campaign_clock(due_at + HOUR):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    assert [message.state for message in emails()] == [state]
    assert len(rows()) == 1
    assert [str(key) for key in provider.keys].count(mine) == 1
    with campaign_clock(due_at + HOUR), pytest.raises(DatabaseError):
        forge(rows()[0])


def test_one_try_is_enough_to_end_it(invited):  # noqa: F811
    """The mail service took no email yet, but was asked once: cancelled on the
    next try, while the Family is missing, the reminder stays skipped."""
    harness, path, provider, due_at = invited
    provider.status = Status.TRANSIENT
    with campaign_clock(due_at):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    (first,) = emails()
    assert (first.state, first.attempt) == ("retry_wait", 1)
    missing(harness)
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_outbox_message SET not_before=created_at WHERE id=%s",
            [first.pk],
        )
    retry_now([first])
    with campaign_clock(due_at + MINUTE):
        single(harness, path, first.task_id)
    first.refresh_from_db()
    assert (first.state, first.attempt) == ("cancelled", 1)
    assert [row.reason for row in rows()] == ["family_ineligible"]
    back(harness)
    with campaign_clock(due_at + HOUR):
        plan()
        assert len(rows()) == 1
        with pytest.raises(IntegrityError, match="new deliverability"):
            forge(rows()[0])


def test_the_no_reminders_workgroup_gets_none(skipped):
    """A Family put in the WorkGroup while it was missing."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    back(harness)
    set_workgroup(harness, NAME)
    record(NAME, {1})
    send(harness, path, due_at + HOUR)
    assert len(rows()) == 1 and len(provider.calls) == before


def test_the_campaigns_end_ends_it(skipped):
    """Back after the end, or made again and still waiting then: none goes."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    harness.campaign.refresh_from_db()
    ends_at = harness.campaign.active_configuration.ends_at
    back(harness)
    with campaign_clock(ends_at), pytest.raises(DatabaseError):
        forge(rows()[0])
    with campaign_clock(ends_at - MINUTE):
        plan()
        assert len(rows()) == 2
    send(harness, path, ends_at)
    assert len(provider.calls) == before
    assert "succeeded" not in {row.state for row in rows()}


@pytest.mark.parametrize("before_return", [True, False])
def test_a_stopped_reminder_stays_stopped(
    skipped,
    auth_service,  # noqa: F811
    google,  # noqa: F811
    before_return,
):
    """Stopped before the Family is back, nothing is made; stopped after it was
    made again, that email is cancelled unsent."""
    harness, path, provider, due_at, _first = skipped
    signed_in()
    before = len(provider.calls)
    definition = ScheduleDefinition.objects.get(kind="reminder")
    if not before_return:
        back(harness)
        with campaign_clock(due_at + HOUR):
            plan()
            prepare_all(harness)
    with campaign_clock(due_at + HOUR):
        stop(harness.campaign, definition=definition, unreached=int(before_return))
    if before_return:
        back(harness)
        with campaign_clock(due_at + HOUR), pytest.raises(DatabaseError):
            forge(rows()[0])
    send(harness, path, due_at + 2 * HOUR)
    assert len(provider.calls) == before
    assert [row.reason for row in rows()] == ["family_ineligible"] + (
        [] if before_return else ["send_stopped"]
    )


def test_a_pause_keeps_it_until_mail_resumes(skipped):
    """Made while mail is paused, it waits; resumed, it goes once."""
    harness, path, provider, due_at, first = skipped
    principal = user("admin@example.org")
    before = len(provider.calls)
    with campaign_clock(due_at + MINUTE):
        control(harness.campaign, "pause")
    back(harness)
    with campaign_clock(due_at + MINUTE):
        assert read(first, principal)["paused"]
    send(harness, path, due_at + HOUR)
    assert len(rows()) == 2 and len(provider.calls) == before
    with campaign_clock(due_at + HOUR):
        control(harness.campaign, "resume")
    for hours in (2, 3):
        send(harness, path, due_at + hours * HOUR)
    assert [message.state for message in emails()] == ["cancelled", "delivered"]
    assert len(provider.calls) == before + 1


def edit(harness, *patch):
    """Apply a configuration change, as the installer would."""
    store = harness.service.store
    assert change(store, store.active(), uuid4(), list(patch)).state == "applied"


@pytest.mark.parametrize("reason", ["family_responded", "workgroup_excluded"])
def test_a_rule_that_starts_while_it_waits_stops_it(skipped, reason):
    """The Family answers, or joins the No-reminders WorkGroup, after the
    reminder was made again and before it goes: it is cancelled unsent."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    if reason == "workgroup_excluded":
        set_workgroup(harness, NAME)
        record(NAME, {2})
    back(harness)
    if reason == "workgroup_excluded":
        record(NAME, {2})
    with campaign_clock(due_at + HOUR):
        plan()
        prepare_all(harness)
        assert [row.state for row in rows()] == ["skipped", "pending"]
    if reason == "workgroup_excluded":
        record(NAME, {1})
    else:
        answered(harness)
    for hours in (1, 2):
        send(harness, path, due_at + hours * HOUR)
    assert [row.reason for row in rows()] == ["family_ineligible", reason]
    assert [message.state for message in emails()] == ["cancelled"] * 2
    assert len(provider.calls) == before


def test_a_moved_reminder_goes_at_its_new_time(skipped):
    """Moved to a later day while it waits to go again: nothing goes at the old
    time, and one email at the new one."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    back(harness)
    with campaign_clock(due_at + HOUR):
        plan()
        definition = ScheduleDefinition.objects.get(kind="reminder")
        values = {"date": "2054-10-08"}
        edit(
            harness,
            {
                "operation": "update",
                "section": "schedules",
                "id": str(definition.pk),
                "values": values,
            },
        )
    moved = ScheduleDefinition.objects.get(kind="reminder").current_revision.due_at
    assert moved > due_at + 48 * HOUR
    send(harness, path, due_at + 2 * HOUR)
    assert len(provider.calls) == before
    for hours in (0, 1):
        send(harness, path, moved + hours * HOUR)
    mine = [message for message in emails() if message.state == "delivered"]
    assert len(mine) == 1


@pytest.mark.parametrize("made", [False, True])
def test_a_removed_reminder_never_comes_back(skipped, made):
    """Removed before the Family is back, or while it waits to go again."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    definition = ScheduleDefinition.objects.get(kind="reminder")
    if made:
        back(harness)
    with campaign_clock(due_at + HOUR):
        plan()
        edit(
            harness,
            {"operation": "remove", "section": "schedules", "id": str(definition.pk)},
        )
    if not made:
        back(harness)
    for hours in (2, 3):
        send(harness, path, due_at + hours * HOUR)
    assert len(rows()) == 1 + made and len(provider.calls) == before


def test_send_to_the_rest_brings_one_email(
    skipped,
    auth_service,  # noqa: F811
    google,  # noqa: F811
):
    """Stopped after the skip, then sent to the rest: the Family that is back
    gets that email, and not the old one too."""
    harness, path, provider, due_at, _first = skipped
    admin, _ = signed_in()
    before = len(provider.calls)
    definition = ScheduleDefinition.objects.get(kind="reminder")
    stamp_deliveries(due_at - 24 * HOUR)
    with campaign_clock(due_at + HOUR):
        stop(harness.campaign, definition=definition, unreached=1)
    back(harness)
    with campaign_clock(due_at + 2 * HOUR):
        plan()
        assert len(rows()) == 1
        send_rest(admin, harness)
    for hours in (3, 4):
        send(harness, path, due_at + hours * HOUR)
    assert [message.state for message in emails()] == ["cancelled", "delivered"]
    assert len(provider.calls) == before + 1


@pytest.mark.parametrize(
    ("end_date", "goes"), [("2054-10-07", False), ("2054-11-10", True)]
)
def test_the_campaigns_end_counts_as_it_stands_then(skipped, end_date, goes):
    """The end is moved while the Family is missing: an hour after the earlier
    of the old end and the new one, only a later new end lets it go."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    harness.campaign.refresh_from_db()
    ends = [harness.campaign.active_configuration.ends_at]
    store = harness.service.store
    with campaign_clock(due_at + HOUR):
        request, _ = end_request(store, harness.campaign, uuid4(), "edit_end", end_date)
        with task_login(ServiceRole.CONFIG_INSTALLER, exact=True):
            assert installed(store, request.request_id).state == "applied"
    harness.campaign.refresh_from_db()
    ends.append(harness.campaign.active_configuration.ends_at)
    assert (ends[1] > ends[0]) is goes
    back(harness)
    send(harness, path, min(ends) + HOUR)
    assert len(rows()) == 1 + goes and len(provider.calls) == before + goes


def test_two_planners_make_it_once(skipped):
    """Two sweeps at the same moment: one email's work."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    back(harness)
    barrier, errors = Barrier(2), []

    def sweep():
        """One scheduler's sweep; the other may hold the scheduler's lock. No
        role is made for it: two at once can't make the same one."""
        try:
            barrier.wait(30)
            with scheduler_session() as guard:
                FamilyScheduleProducer(uuid4())(guard)
        except SchedulerBusy:
            pass
        except Exception as error:  # noqa: BLE001
            errors.append(error)
        finally:
            connections.close_all()

    with campaign_clock(due_at + HOUR):
        threads = [Thread(target=sweep) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        assert not errors and not any(thread.is_alive() for thread in threads)
    assert len(rows()) == 2
    send(harness, path, due_at + HOUR)
    assert len(provider.calls) == before + 1


def backup():
    """Every row of every table, as a backup taken now holds them."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT quote_ident(tablename) FROM pg_tables WHERE schemaname='public'"
        )
        tables = [name for (name,) in cursor.fetchall()]
        saved = {}
        for table in tables:
            with cursor.copy(f"COPY public.{table} TO STDOUT (FORMAT binary)") as copy:
                saved[table] = b"".join(bytes(part) for part in copy)
    return saved


def restore(saved):
    """Put the database back to ``saved``: whatever came after it is gone."""
    names = ",".join(f"public.{table}" for table in saved)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(f"TRUNCATE {names}")
        for table, data in saved.items():
            with cursor.copy(f"COPY public.{table} FROM STDIN (FORMAT binary)") as copy:
                copy.write(data)
        cursor.execute("SET LOCAL session_replication_role = origin")


@pytest.mark.parametrize("sent", [True, False])
@pytest.mark.parametrize("decision", [None, "assumed_delivered", "resend_authorized"])
def test_a_restore_holds_what_may_have_been_made_again(
    skipped,
    auth_service,  # noqa: F811
    google,  # noqa: F811
    decision,
    sent,
):
    """A backup is taken while the Family is missing; then (``sent``) it is
    back and gets the reminder made again, and the server is put back to the
    backup. The review holds that reminder, though its own data says it was
    skipped, so the next return sends it only if an Administrator chose Send
    these again: a second copy if it had gone out, the first if it had not."""
    harness, path, provider, due_at, _first = skipped
    saved = backup()
    if sent:
        back(harness)
        send(harness, path, due_at + HOUR)
        assert [message.state for message in emails()] == ["cancelled", "delivered"]
    before = len(provider.calls)
    restore(saved)
    assert [message.state for message in emails()] == ["cancelled"]
    now = due_at + 2 * HOUR
    with campaign_clock(now):
        begin(due_at + MINUTE)
        signed_in()
        # Family 1's reminder, and both emails of Family 2, which was never
        # eligible: its lost history may differ (#537).
        assert holds_needed() == 3
        assert as_web(list_held_emails_for) == 3
        hold = held(target=f"family:{family_one().pk}").get()
        assert hold.definition.kind == "reminder"
        # Neither can be emailed, so nothing would go now, whatever is decided.
        with task_login(ServiceRole.WEB, exact=True):
            groups = review_state().groups
        assert [(g.kind, g.unreviewed, g.reachable) for g in groups] == [
            ("initial", 1, 0),
            ("reminder", 2, 0),
        ]
        if decision:
            as_web(
                settle_held_email,
                hold_id=hold.pk,
                expected_version=hold.version,
                state=decision,
                evidence="Compared with the mail service's sent log.",
            )
        as_web(
            release_review,
            request_id=uuid4(),
            expected_runtime_version=SystemConfiguration.objects.get().version,
        )
    back(harness)
    with campaign_clock(now + HOUR):
        if decision is None:
            # Back, so Send these again would send it now: it is counted.
            with task_login(ServiceRole.WEB, exact=True):
                groups = held_emails().groups
            assert [(g.kind, g.unreviewed, g.reachable) for g in groups] == [
                ("initial", 1, 0),
                ("reminder", 2, 1),
            ]
        if decision != "resend_authorized":
            with pytest.raises(IntegrityError, match="new deliverability"):
                forge(rows()[0])
    for hours in (1, 2):
        send(harness, path, now + hours * HOUR)
    again = decision == "resend_authorized"
    assert len(rows()) == 1 + again
    assert len(provider.calls) == before + again


def test_a_later_reminder_replaces_it(skipped):
    """Two hours or less before the next reminder, only that one goes; earlier,
    this one goes and the next at its own time."""
    harness, path, provider, due_at, _first = skipped
    before = len(provider.calls)
    later = add_second_reminder(harness, "2054-10-06")
    back(harness)
    with campaign_clock(later - 3 * HOUR):
        forge(rows()[0])
    with campaign_clock(later - HOUR / 2), pytest.raises(IntegrityError, match="new"):
        forge(rows()[0])
    with campaign_clock(later - INSIDE):
        plan()
    assert [row.due_at for row in rows()] == [due_at, later]
    with campaign_clock(later - INSIDE), pytest.raises(IntegrityError, match="new"):
        forge(rows()[0])
    send(harness, path, later)
    assert [message.state for message in emails()] == ["cancelled", "delivered"]
    assert len(provider.calls) == before + EXTRA + 1


@pytest.mark.parametrize("planned", [True, False])
def test_the_later_of_two_missed_reminders_comes_back(skipped, planned):
    """Missing for both, then back: one email, the later reminder's. ``planned``
    has the Family back for a moment as the second one was planned, so that
    one was skipped too; otherwise it was never planned for the Family."""
    harness, path, provider, due_at, _first = skipped
    later = add_second_reminder(harness, "2054-10-06")
    if planned:
        back(harness)
        with campaign_clock(later - INSIDE):
            plan()
        assert [row.due_at for row in rows()] == [due_at, later]
        missing(harness)
    send(harness, path, later)
    before = len(provider.calls)
    assert not [message for message in emails() if message.state == "delivered"]
    assert {row.state for row in rows()} == {"skipped"}
    assert len(rows()) == 1 + planned
    back(harness)
    with campaign_clock(later + HOUR), pytest.raises(IntegrityError, match="new"):
        forge(rows()[0])
    for hours in (1, 2):
        send(harness, path, later + hours * HOUR)
    (mine,) = [message for message in emails() if message.state == "delivered"]
    assert reminders().get(outbox_id=mine.pk).due_at == later
    assert len(provider.calls) == before + 1


def test_a_removed_later_reminder_still_ends_it(skipped):
    """The later reminder had work for the Family, and was then removed: the
    earlier one stays skipped, whatever became of the later one."""
    harness, path, provider, due_at, _first = skipped
    later = add_second_reminder(harness, "2054-10-06")
    back(harness)
    with campaign_clock(later - INSIDE):
        plan()
        assert len(rows()) == 2
        second = ScheduleDefinition.objects.get(current_revision__due_at=later)
        edit(
            harness,
            {"operation": "remove", "section": "schedules", "id": str(second.pk)},
        )
    # A new return, after the skip, so that only the removed one speaks.
    missing(harness)
    back(harness)
    before = len(provider.calls)
    with campaign_clock(due_at + HOUR), pytest.raises(IntegrityError, match="new"):
        forge(rows()[0])
    send(harness, path, due_at + HOUR)
    assert len(rows()) == 2 and len(provider.calls) == before


def test_an_invitation_that_a_restore_assumed_sent_counts(skipped):
    """No record of its delivery, but an Administrator assumed it was sent."""
    harness, path, provider, due_at, _first = skipped
    back(harness)
    row = rows()[0]
    before = len(provider.calls)
    with unguarded():
        ScheduleFulfillment.objects.filter(
            definition__kind="initial", target=row.target
        )._raw_delete("default")
    with campaign_clock(due_at + HOUR), pytest.raises(IntegrityError, match="new"):
        forge(row)
    with unguarded():
        RestoreDeliveryHold.objects.create(
            restore_id=uuid4(),
            definition=ScheduleDefinition.objects.get(kind="initial"),
            mode=row.mode,
            target=row.target,
            slot="once",
            backup_at=due_at,
            window_start=due_at,
            window_end=due_at,
            discovery="inventory",
            state="assumed_delivered",
            evidence="In the sent log.",
            actor_id=uuid4(),
            correlation_id=uuid4(),
        )
    with campaign_clock(due_at + HOUR):
        forge(row)
        plan()
    assert len(rows()) == 2 and len(provider.calls) == before


def test_a_changed_text_makes_one_email(skipped):
    """The words are changed while it waits to go again: the waiting email is
    dropped, and the Family gets one, with the new words."""
    harness, path, _provider, due_at, _first = skipped
    back(harness)
    with campaign_clock(due_at + HOUR):
        plan()
        definition = ScheduleDefinition.objects.get(kind="reminder")
        words = content(
            str(harness.campaign.pk),
            kind="email",
            slot="reminder",
            text="Changed words {{ family_code }} {{ family_url }}",
        )
        edit(
            harness,
            {"operation": "add", "section": "content", **words},
            {
                "operation": "update",
                "section": "schedules",
                "id": str(definition.pk),
                "values": {
                    "template_version": words["id"],
                    "subject": words["values"]["subject"],
                },
            },
        )
    for hours in (2, 3):
        send(harness, path, due_at + hours * HOUR)
    sent = [message for message in emails() if message.state == "delivered"]
    assert len(sent) == 1
    definition.refresh_from_db()
    newest = reminders().get(outbox_id=sent[0].pk)
    assert newest.revision_id == definition.current_revision_id


def test_many_families_back_at_once(invited):  # noqa: F811
    """Four missing as the reminder went: counted as Couldn't be emailed, then
    as remaining, then sent, one email each."""
    harness, path, provider, due_at = invited
    gone = (1, *(10000 + index for index in range(3)))
    with campaign_clock(due_at):
        plan()
        prepare_all(harness)
    missing(harness, *gone)
    send(harness, path, due_at)
    before = len(provider.calls)
    with campaign_clock(due_at + HOUR):
        counts = figures(harness)
        assert (counts.sent, counts.unreachable, counts.remaining) == (
            EXTRA + 1 - len(gone),
            len(gone),
            0,
        )
        back(harness)
        plan()
        counts = figures(harness)
        assert (counts.unreachable, counts.remaining) == (0, len(gone))
    for hours in (1, 2):
        send(harness, path, due_at + hours * HOUR)
    assert len(provider.calls) == before + len(gone)
    with campaign_clock(due_at + 2 * HOUR):
        counts = figures(harness)
    assert (counts.sent, counts.unreachable, counts.remaining) == (EXTRA + 1, 0, 0)


def test_testing_mode_follows_the_same_rule(families, monkeypatch):  # noqa: F811
    """A rehearsal shows what Production does, at the Testing recipient."""
    harness, path = families
    harness, provider = invite(harness, path, monkeypatch, production=False)
    due_at = add_reminder(harness)
    with campaign_clock(due_at):
        plan()
        prepare_all(harness)
    missing(harness)
    send(harness, path, due_at)
    assert [message.state for message in emails()] == ["cancelled"]
    before = len(provider.calls)
    back(harness)
    for hours in (1, 2):
        send(harness, path, due_at + hours * HOUR)
    assert [message.state for message in emails()] == ["cancelled", "delivered"]
    assert len(provider.calls) == before + 1


def test_the_migrations_check_refuses_another_function(invited):  # noqa: F811
    """The frozen file's closing check passes on what it installs, and raises
    with a function that differs, such as one that admits invitations only."""
    text = (FILES / "migrations/0289_reminder_again.sql").read_text()
    start = text.index("CREATE OR REPLACE FUNCTION")
    kept = text[text.index("SELECT set_config(") : start]
    function = text[start : text.index("-- Refuse to commit")]
    check = text[text.index("DO $check$") :]
    other = function.replace(
        "d.kind IN ('initial','reminder') AND", "d.kind='initial' AND"
    ).replace("d.kind IN ('initial','reminder')\n", "d.kind='initial'\n")
    assert other != function
    with connection.cursor() as cursor, transaction.atomic():
        cursor.execute("RESET SESSION AUTHORIZATION")
        for statement in (kept, function, check, other):
            cursor.execute(statement)
        with pytest.raises(DatabaseError, match="Migration 0289"), transaction.atomic():
            cursor.execute(check)
        transaction.set_rollback(True)
