"""Send to the rest after a reminder's date has passed (#2563).

The Administrator decided (2026-12-03): "A family should never get a
reminder before it gets an invitation. If reminders go out before family X
gets an invitation, then family X just skips that reminder." Send to the
rest of a stopped invitation gives it its own time, one minute earlier, so
it works after a reminder's time has passed; each Family it reaches skips
the reminders already sent. A stopped reminder's resend due at once is
owed only to Families whose invitation came before the stopped reminder's
time. Each test stops sends as Stop this send's tests do (#531) and sends
to the synthetic Families with a fake provider through the real
restricted logins. See the background-processing spec, "Reminders already
sent".

The database records rows with its own clock while these tests move only
the campaign clock, so ``stamp_deliveries`` and ``made_at`` give the rows
the planning reads their campaign times, as Production would record them.
"""

from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils.html import escape

from parishkit.stewardship.accounts import family_send_rest_commands as rests
from parishkit.stewardship.accounts import family_send_stop_commands as stops
from parishkit.stewardship.accounts.content_forms import revision_patch
from parishkit.stewardship.campaigns import family_schedule_planning as planning
from parishkit.stewardship.campaigns.family_schedule_planning import plan_family
from parishkit.stewardship.campaigns.family_send_stop import (
    RESEND_CUTOFF_SQL,
    resend_cutoffs,
)
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import (
    RestoreDeliveryHold,
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.schedules import occurrence_key
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import (
    delivery_bulk,
    family_mail_delivery_tasks,
    send_rest_offer,
)
from parishkit.stewardship.jobs.delivery_reads import INVITATION_AFTER_REMINDER_TEXT
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.jobs.send_progress import count_send, read_send

from ..campaign_factory import schedule as schedule_row
from .auth_builders import auth_service, google, signed_in, unguarded  # noqa: F401
from .automation_builders import paired
from .campaign_builders import campaign_clock, change
from .task_logins import task_login
from .test_delivery_resolution_postgresql import resolve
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
from .test_family_mail_prepare_ahead_postgresql import add_reminder
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_rest_postgresql import (
    PAGE,
    install,
    invitation,
    made_at,
    offer_state,
    pending_change,
    post,
    prepare_each,
    requested,
    send_everything,
    stamp_deliveries,
    token_of_body,
)
from .test_family_send_stop_postgresql import production, retry_now, stop, stop_as_admin
from .test_outbox_boundaries_postgresql import control
from .test_stuck_mail_postgresql import administrator, end_run

pytestmark = pytest.mark.django_db(transaction=True)

# The frozen file that installs the resume plan's new view.
MIGRATION = (
    Path(rests.__file__).resolve().parents[1]
    / "schema/migrations/0211_resend_after_reminder.sql"
)
# The preview's lines for the reminders, and Stop this send's caution.
SKIPPED = escape(str(rests.REMINDERS_SKIPPED))
LATE = str(rests.REMINDER_LATE)
# Family email history, which counts each send's held Families.
HISTORY = "/admin/mail/family-history/"


def reminder(index=0):
    """The ``index``-th reminder schedule by due time, with its revision."""
    return list(
        ScheduleDefinition.objects.select_related("current_revision")
        .filter(kind="reminder")
        .order_by("current_revision__due_at")
    )[index]


def add_second_reminder(harness, date):
    """Add a reminder on ``date`` sending the first reminder's email;
    return its due time."""
    first = reminder()
    row = schedule_row(
        str(harness.campaign.pk),
        kind="reminder",
        date=date,
        template_version=first.current_revision.values["template_version"],
        subject=first.current_revision.values["subject"],
    )
    store = harness.service.store
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [{"operation": "add", "section": "schedules", **row}],
        ).state
        == "applied"
    )
    return ScheduleDefinition.objects.get(pk=UUID(row["id"])).current_revision.due_at


def stopped_after(harness, path, monkeypatch, count, *, provider, definition, at):
    """Send ``definition``'s current revision at ``at`` until ``count`` more
    of its emails land, then stop it; the rest of the batch is cancelled
    as stopped an hour later. Returns the Families it reached and that
    later time, with every delivery stamped at ``at``."""
    _one_batch(monkeypatch)
    last = len(provider.calls) + count
    revision = definition.current_revision_id

    def stop_after(calls):
        """Stop the send once its ``count``-th email is sent."""
        if calls == last:
            stop_as_admin(harness.campaign, definition=definition)

    provider.on_call = stop_after
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(at):
        send_everything(harness, path)
    mine = OutboxMessage.objects.filter(
        semantic_key__in=ScheduleOccurrence.objects.filter(revision_id=revision).values(
            "pk"
        )
    )
    held = list(mine.exclude(state="delivered"))
    retry_now(held)
    later = at + timedelta(hours=1)
    with campaign_clock(later):
        for message in held:
            single(harness, path, message.task_id)
    provider.on_call = None
    stamp_deliveries(at)
    reached = set(mine.filter(state="delivered").values_list("family_id", flat=True))
    assert len(reached) == count
    return reached, later


def send_rest(admin, harness, words=()):
    """Preview and confirm the offer line's Send to the rest, checking the
    preview says each of ``words``; apply the change. Returns the
    preview's text."""
    body = post(admin, action="rest_preview").content.decode()
    for line in words:
        assert line in body, line
    done = post(admin, action="rest_confirm", token=token_of_body(body))
    assert done.status_code == 200, done.content.decode()
    request = requested().order_by("-created_at").first()
    assert install(harness, request.pk).state == "applied"
    return body


def reminder_emails(definition):
    """The emails of every revision of reminder ``definition``."""
    return OutboxMessage.objects.filter(
        semantic_key__in=ScheduleOccurrence.objects.filter(
            definition_id=definition.pk
        ).values("pk")
    )


def assert_no_reminder_before_its_invitation():
    """No Family's reminder email was made before its invitation was
    delivered, and every Family's reminders come after it."""
    for message in OutboxMessage.objects.filter(purpose="reminder"):
        invited = OutboxMessage.objects.filter(
            purpose="initial", family_id=message.family_id, state="delivered"
        ).order_by("updated_at")
        assert invited.exists(), message.family_id
        assert invited.first().updated_at < message.created_at


@pytest.mark.parametrize("mode", ["testing", "production"])
def test_the_rest_get_the_invitation_and_skip_the_reminders_already_sent(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    mode,
):
    """The spec's example with fewer Families: the invitation is stopped
    after one Family got it; reminder 1 reaches that Family, the others'
    wait behind the stopped invitation. After reminder 1's time, Send to the
    rest is ready, keeps the invitation's time one minute earlier and says
    reminders already sent are skipped. Right after the change applies,
    before planning, the panel shows the new invitation send, reminder 1
    counts the rest as held, and Stop this send names the invitation. The
    rest get the invitation and their reminder 1 is coalesced into it,
    never sent; reminder 2 reaches every Family at its time; no Family's
    reminder precedes its invitation. In Production too, with
    ``PREPARE_AHEAD`` pinned: it looks ahead only for reminder-only
    groups, so it never reaches these Families early."""
    harness, path = families
    cycle = 0
    if mode == "production":
        harness = production(harness)
        harness.campaign.refresh_from_db()
        cycle = harness.campaign.production_cycle
        monkeypatch.setattr(planning, "PREPARE_AHEAD", timedelta(hours=2))
    admin, _ = signed_in()
    first_due = add_reminder(harness)
    second_due = add_second_reminder(harness, "2054-10-06")
    first, second = reminder(0), reminder(1)
    stopped = invitation()
    provider = Provider()
    reached, _ = stopped_after(
        harness,
        path,
        monkeypatch,
        1,
        provider=provider,
        definition=stopped,
        at=stopped.current_revision.due_at,
    )
    with campaign_clock(first_due):
        send_everything(harness, path)
        stamp_deliveries(first_due)
        held = count_send(
            harness.campaign.pk,
            first.pk,
            first.current_revision_id,
            "reminder",
            mode,
            cycle,
            _now(),
        )
        assert (held.sent, held.waiting, held.remaining) == (1, EXTRA, 0)
    assert len(provider.calls) == 2
    now = first_due + timedelta(days=1)
    with campaign_clock(now):
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "ready"
        assert f"{EXTRA} Families not reached." in page
        body = send_rest(admin, harness, [SKIPPED, f"Families who get it: {EXTRA}."])
        assert "can't be sent to the rest" not in body
        renewed = invitation()
        assert renewed.current_revision.due_at == (
            stopped.current_revision.due_at - timedelta(minutes=1)
        )
        # The panel right after the change is applied, before planning:
        # the new invitation send is in progress, reminder 1 is not.
        send = read_send(harness.campaign.pk, mode, cycle, _now())
        assert (send.definition_id, send.revision_id) == (
            renewed.pk,
            renewed.current_revision_id,
        )
        assert send.remaining == EXTRA and send.stoppable
        held = count_send(
            harness.campaign.pk,
            first.pk,
            first.current_revision_id,
            "reminder",
            mode,
            cycle,
            _now(),
        )
        assert (held.waiting, held.remaining, held.in_progress) == (EXTRA, 0, False)
        # The Mail queue's Family send panel follows the new invitation
        # send, which holds nothing itself; reminder 1's held Families show
        # on Family email history, the record of every send.
        page = admin.get(PAGE).content.decode()
        panel = page.split('id="send-progress"', 1)[1].split("</section>", 1)[0]
        assert ">Invitation email</h2>" in panel
        assert "Held: earlier email not sent yet" not in panel
        assert f"<dt>Held</dt><dd>{EXTRA}</dd>" in admin.get(HISTORY).content.decode()
        preview = post(admin, action="stop_preview").content.decode()
        named = preview.split("data-stop-preview data-live-hold-open>")[1]
        assert named.startswith("\n<p>Invitation email")
        assert escape(str(stops.REMINDERS_WAIT)) in preview
        post(admin, action="stop_cancel")
    with campaign_clock(now + timedelta(minutes=1)):
        send_everything(harness, path)
        stamp_deliveries(now + timedelta(minutes=1))
    assert len(provider.calls) == 2 + EXTRA
    rest = ScheduleOccurrence.objects.filter(
        revision_id=first.current_revision_id
    ).exclude(target__in=[f"family:{family}" for family in reached])
    assert rest.count() == EXTRA
    assert set(rest.values_list("state", "reason")) == {
        ("coalesced", "missed_family_recovery")
    }
    assert reminder_emails(first).count() == 1
    with campaign_clock(now + timedelta(minutes=2)):
        done = count_send(
            harness.campaign.pk,
            first.pk,
            first.current_revision_id,
            "reminder",
            mode,
            cycle,
            _now(),
        )
        assert (done.sent, done.waiting, done.not_needed) == (1, 0, EXTRA)
    with campaign_clock(second_due):
        send_everything(harness, path)
    seconds = reminder_emails(second)
    assert seconds.count() == EXTRA + 1
    assert {message.state for message in seconds} == {"delivered"}
    assert reminder_emails(first).count() == 1
    assert_no_reminder_before_its_invitation()


def test_a_reminder_falling_due_while_the_limit_puts_off_the_invitation_is_skipped(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The rolling daily limit puts off every invitation's email after it
    is prepared; reminder 1 falls due meanwhile. Dispatch plans each Family
    again: the invitation goes out and the reminder is coalesced into it,
    so no reminder email exists."""
    harness, path = families
    signed_in()
    first_due = add_reminder(harness)
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(invitation().current_revision.due_at):
        plan()
        prepare_all(harness)
        prepare_each(harness)
        with monkeypatch.context() as limited:
            limited.setattr(
                family_mail_delivery_tasks, "over_daily_limit", lambda *_: True
            )
            for message in OutboxMessage.objects.all():
                single(harness, path, message.task_id)
    assert provider.calls == []
    waiting = list(OutboxMessage.objects.all())
    assert len(waiting) == EXTRA + 1
    assert {message.state for message in waiting} <= {"pending", "retry_wait"}
    retry_now(waiting)
    with campaign_clock(first_due + timedelta(minutes=1)):
        for message in waiting:
            single(harness, path, message.task_id)
    assert len(provider.calls) == EXTRA + 1
    assert set(OutboxMessage.objects.values_list("purpose", "state")) == {
        ("initial", "delivered")
    }
    skipped = ScheduleOccurrence.objects.filter(definition_id=reminder().pk)
    assert skipped.count() == EXTRA + 1
    assert set(skipped.values_list("state", "reason")) == {
        ("coalesced", "missed_family_recovery")
    }


def stopped_twice(harness, path, monkeypatch, provider):
    """The invitation stopped after two Families got it, then reminder 1
    stopped after one of them got it. Returns those two Families, the one
    reminder 1 reached and when the reminder's stop settled."""
    first_due = add_reminder(harness)
    stopped = invitation()
    invited, _ = stopped_after(
        harness,
        path,
        monkeypatch,
        2,
        provider=provider,
        definition=stopped,
        at=stopped.current_revision.due_at,
    )
    reminded, later = stopped_after(
        harness,
        path,
        monkeypatch,
        1,
        provider=provider,
        definition=reminder(),
        at=first_due,
    )
    assert reminded < invited
    return invited, reminded, later


def test_a_stopped_reminder_is_sent_only_to_families_invited_before_its_time(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The invitation is stopped after two Families got it, reminder 1
    after one of them got it. The invitation, ready although reminder 1's
    time has passed, is sent to the rest; their reminder 1 stays skipped as
    stopped. Reminder 1's own Send to the rest then counts and emails only
    the other Family invited before its time: the Families reached late
    skip it, in the line, the preview and planning alike."""
    harness, path = families
    admin, _ = signed_in()
    provider = Provider()
    invited, reminded, later = stopped_twice(harness, path, monkeypatch, provider)
    first = reminder()
    with campaign_clock(later):
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "ready"
        line = page.split("data-rest-slot")[1]
        assert "Invitation email stopped" in line
        assert f"{EXTRA - 1} Families not reached." in line
        send_rest(admin, harness, [SKIPPED])
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        stamp_deliveries(later + timedelta(minutes=1))
    assert len(provider.calls) == 3 + EXTRA - 1
    late = ScheduleOccurrence.objects.filter(
        revision_id=first.current_revision_id
    ).exclude(target__in=[f"family:{family}" for family in invited])
    assert set(late.values_list("state", "reason")) == {("skipped", "send_stopped")}
    now = later + timedelta(minutes=2)
    with campaign_clock(now):
        page = admin.get(PAGE).content.decode()
        line = page.split("data-rest-slot")[1]
        assert offer_state(page) == "ready" and "Reminder email stopped" in line
        assert "1 Family not reached." in line
        assert (
            send_rest_offer.owed_afresh(
                harness.campaign.pk, first.pk, "reminder", "testing", 0
            )
            == 1
        )
        send_rest(admin, harness, [LATE, "Families who get it: 1."])
        made_at(first, now)
        renewed = reminder()
        assert renewed.current_revision.due_at == now
        counts = count_send(
            harness.campaign.pk,
            first.pk,
            renewed.current_revision_id,
            "reminder",
            "testing",
            0,
            _now(),
        )
        assert counts.remaining == 1
    before = set(reminder_emails(first).values_list("pk", flat=True))
    with campaign_clock(now + timedelta(minutes=1)):
        send_everything(harness, path)
    again = reminder_emails(first).exclude(pk__in=before)
    assert set(again.values_list("family_id", "state")) == {
        (next(iter(invited - reminded)), "delivered")
    }
    assert not ScheduleOccurrence.objects.filter(
        revision_id=renewed.current_revision_id
    ).exclude(target__in=[f"family:{family}" for family in invited])
    assert_no_reminder_before_its_invitation()


def test_a_stopped_reminder_dated_later_reaches_the_families_invited_late(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The same stops, but reminder 1 re-dated to a later time (an edit
    still ahead when made) instead of sent to the rest: a new reminder at
    that time, owed by the normal rules, so the Families reached late get
    it then, after their invitation, as does the other Family the stop
    skipped."""
    harness, path = families
    admin, _ = signed_in()
    provider = Provider()
    invited, reminded, later = stopped_twice(harness, path, monkeypatch, provider)
    first = reminder()
    with campaign_clock(later):
        send_rest(admin, harness, [SKIPPED])
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        stamp_deliveries(later + timedelta(minutes=1))
        receipt = pending_change(
            harness,
            [
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(first.pk),
                    "values": {"date": "2054-10-08"},
                }
            ],
        )
        assert install(harness, receipt.request_id).state == "applied"
        made_at(first, later + timedelta(minutes=1))
    redated = reminder()
    assert redated.current_revision.due_at > later + timedelta(days=4)
    before = set(reminder_emails(first).values_list("pk", flat=True))
    with campaign_clock(redated.current_revision.due_at):
        counts = read_send(harness.campaign.pk, "testing", 0, _now())
        assert counts.revision_id == redated.current_revision_id
        assert counts.remaining == EXTRA
        send_everything(harness, path)
    again = reminder_emails(first).exclude(pk__in=before)
    assert again.count() == EXTRA
    assert {message.state for message in again} == {"delivered"}
    assert next(iter(reminded)) not in {message.family_id for message in again}
    assert_no_reminder_before_its_invitation()


def test_a_second_stop_and_send_to_the_rest_moves_two_minutes_earlier(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The new invitation send is stopped too after one more Family got it;
    a second Send to the rest moves it one more minute earlier, a new
    revision, owed only to the Families still not reached."""
    harness, path = families
    admin, _ = signed_in()
    provider = Provider()
    original = invitation()
    due = original.current_revision.due_at
    first, later = stopped_after(
        harness, path, monkeypatch, 1, provider=provider, definition=original, at=due
    )
    with campaign_clock(later):
        send_rest(admin, harness, [f"Families who get it: {EXTRA}."])
    once = invitation()
    assert once.current_revision.due_at == due - timedelta(minutes=1)
    second, again = stopped_after(
        harness,
        path,
        monkeypatch,
        1,
        provider=provider,
        definition=once,
        at=later + timedelta(minutes=1),
    )
    with campaign_clock(again):
        send_rest(admin, harness, [f"Families who get it: {EXTRA - 1}."])
    twice = invitation()
    assert twice.current_revision_id not in {
        original.current_revision_id,
        once.current_revision_id,
    }
    assert twice.current_revision.due_at == due - timedelta(minutes=2)
    with campaign_clock(again + timedelta(minutes=1)):
        send_everything(harness, path)
    last = OutboxMessage.objects.filter(
        semantic_key__in=ScheduleOccurrence.objects.filter(
            revision_id=twice.current_revision_id
        ).values("pk")
    )
    assert last.count() == EXTRA - 1
    assert not (first | second) & set(last.values_list("family_id", flat=True))
    assert len(provider.calls) == EXTRA + 1


def test_an_invitation_in_the_campaigns_first_minute_cant_be_sent_to_the_rest(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """An invitation at the campaign's very start can't move a minute
    earlier: the line says so with the button unavailable, and the preview
    has nothing to confirm."""
    harness, path = families
    admin, _ = signed_in()
    original = invitation()
    receipt = pending_change(
        harness,
        [
            {
                "operation": "update",
                "section": "schedules",
                "id": str(original.pk),
                "values": {"time": "00:00:00"},
            }
        ],
    )
    assert install(harness, receipt.request_id).state == "applied"
    moved = invitation()
    starts_at = harness.campaign.active_configuration.starts_at
    assert moved.current_revision.due_at == starts_at
    _, later = stopped_after(
        harness,
        path,
        monkeypatch,
        1,
        provider=Provider(),
        definition=moved,
        at=starts_at,
    )
    with campaign_clock(later):
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "rule"
        line = page.split("data-rest-slot")[1]
        assert "set for the campaign's first minute" in line
        assert 'aria-disabled="true"' in line and 'type="submit"' not in line
        body = post(admin, action="rest_preview").content.decode()
        assert "data-rest-refused-rule" in body and 'name="token"' not in body
    assert not requested().exists()


def test_once_the_campaigns_end_has_passed_nobody_is_left(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A campaign whose end has passed but which is not closed yet: planning
    emails nobody, so the line says no Family is left, not ready."""
    harness, path = families
    admin, _ = signed_in()
    original = invitation()
    _, later = stopped_after(
        harness,
        path,
        monkeypatch,
        1,
        provider=Provider(),
        definition=original,
        at=original.current_revision.due_at,
    )
    with campaign_clock(later):
        assert offer_state(admin.get(PAGE).content.decode()) == "ready"
    ended = harness.campaign.active_configuration.ends_at + timedelta(hours=1)
    with campaign_clock(ended):
        harness.campaign.refresh_from_db()
        assert harness.campaign.state == "draft"
        assert (
            send_rest_offer.owed_afresh(
                harness.campaign.pk, original.pk, "initial", "testing", 0
            )
            == 0
        )
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "nobody"
        assert escape(str(rests.NO_FAMILY)) in page


def recovery_rows():
    """The paused-delivery resume plan's rows: (Family, definition) to
    (reason, disposition, whether its occurrence exists)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT family_id,definition_id,reason,disposition,"
            "occurrence_id IS NOT NULL FROM stewardship_delivery_family_recovery"
        )
        return {
            (family, definition): (reason, disposition, existing)
            for family, definition, reason, disposition, existing in cursor.fetchall()
        }


def test_the_resume_plan_coalesces_the_reminders_already_sent(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """In Production, paused after Send to the rest of the invitation: the
    resume plan selects each skipped Family's invitation and coalesces its
    reminder 1, whose time has passed, as planning does; once resumed, the
    rest get the invitation and no reminder 1."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    first_due = add_reminder(harness)
    first = reminder()
    provider = Provider()
    stopped = invitation()
    reached, _ = stopped_after(
        harness,
        path,
        monkeypatch,
        1,
        provider=provider,
        definition=stopped,
        at=stopped.current_revision.due_at,
    )
    with campaign_clock(first_due):
        send_everything(harness, path)
        stamp_deliveries(first_due)
    control(harness.campaign, "pause")
    now = first_due + timedelta(days=1)
    with campaign_clock(now):
        send_rest(admin, harness, [SKIPPED])
        renewed = invitation()
        rows = recovery_rows()
        late = {family for family, _ in rows} - reached
        assert len(late) == EXTRA
        for family in late:
            assert rows[(family, renewed.pk)] == ("", "selected", False)
            assert rows[(family, first.pk)] == ("", "coalesced", True)
        control(harness.campaign, "resume")
    retry_now(OutboxMessage.objects.exclude(state="delivered"))
    with campaign_clock(now + timedelta(minutes=1)):
        send_everything(harness, path)
        for message in OutboxMessage.objects.exclude(state="delivered"):
            single(harness, path, message.task_id)
    assert len(provider.calls) == 2 + EXTRA
    rest = ScheduleOccurrence.objects.filter(
        revision_id=first.current_revision_id
    ).exclude(target__in=[f"family:{family}" for family in reached])
    assert set(rest.values_list("state", "reason")) == {
        ("coalesced", "missed_family_recovery")
    }
    assert reminder_emails(first).count() == 1


@pytest.mark.parametrize("reader", ["planning", "resume"])
def test_the_resume_plan_and_planning_skip_a_stopped_reminders_resend(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    reader,
    tmp_path,
):
    """In Production, paused after reminder 1's Send to the rest: the resume
    plan materializes it only for the Family invited before its time, and
    skips an existing occurrence of it for a Family reached late (as
    activation catch-up could have made) as ``invitation_after_reminder``;
    planning, or the resume itself, skips it the same way, and it is never
    selected."""
    harness, path = families
    harness = production(harness)
    harness.campaign.refresh_from_db()
    cycle = harness.campaign.production_cycle
    admin, _ = signed_in()
    provider = Provider()
    invited, reminded, later = stopped_twice(harness, path, monkeypatch, provider)
    first = reminder()
    with campaign_clock(later):
        send_rest(admin, harness, [SKIPPED])
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        stamp_deliveries(later + timedelta(minutes=1))
    control(harness.campaign, "pause")
    now = later + timedelta(minutes=2)
    with campaign_clock(now):
        send_rest(admin, harness, [LATE, "Families who get it: 1."])
        made_at(first, now)
        renewed = reminder()
        everyone = set(
            OutboxMessage.objects.filter(purpose="initial").values_list(
                "family_id", flat=True
            )
        )
        late = sorted(everyone - invited)
        target = f"family:{late[0]}"
        with unguarded():
            ScheduleOccurrence.objects.create(
                definition_id=first.pk,
                revision_id=renewed.current_revision_id,
                mode="production",
                routing="production",
                target=target,
                slot="once",
                due_at=now,
                occurrence_key=occurrence_key(
                    renewed.current_revision_id,
                    "production",
                    target,
                    "once",
                    production_cycle=cycle,
                ),
                production_cycle=cycle,
                actor_id=uuid4(),
                correlation_id=uuid4(),
            )
        rows = {
            family: value
            for (family, definition), value in recovery_rows().items()
            if definition == first.pk
        }
        other = next(iter(invited - reminded))
        assert rows[other] == ("", "selected", False)
        assert rows[late[0]] == ("invitation_after_reminder", "skipped", True)
        assert not set(late[1:]) & set(rows)
        if reader == "resume":
            # The resume an Administrator makes, whose effect applies the
            # plan: Pause and resume mail's, through pk-admin post.
            from .admin_cli_helpers.generic import runner as generic_runner

            run = generic_runner(auth_service, monkeypatch, tmp_path, harness.rings)
            _, secret, _ = paired(auth_service)
            code, page, _ = run("get", "delivery_control", secret=secret)
            assert code == 0, page
            code, preview, _ = run(
                "post",
                "--from",
                run.save(page, "controls"),
                "--form",
                "preview_resume",
                "reason=Reviewed",
                secret=secret,
            )
            assert code == 0, preview
            code, landed, _ = run(
                "post",
                "--from",
                run.save(preview, "preview"),
                "--form",
                "confirm",
                "--yes",
                secret=secret,
            )
            assert code == 0, landed
        else:
            with scheduler_session() as guard:
                result = plan_family(guard, family_id=late[0], worker_id=uuid4())
            assert result.skipped == 1 and result.selected is None
    occurrence = ScheduleOccurrence.objects.get(
        revision_id=renewed.current_revision_id, target=target
    )
    assert (occurrence.state, occurrence.reason) == (
        "skipped",
        "invitation_after_reminder",
    )
    if reader == "resume":
        before = set(reminder_emails(first).values_list("pk", flat=True))
        with campaign_clock(now + timedelta(minutes=1)):
            send_everything(harness, path)
        again = reminder_emails(first).exclude(pk__in=before)
        assert list(again.values_list("family_id", "state")) == [(other, "delivered")]


def test_sent_mail_never_resends_a_reminder_the_family_skips(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A reminder email whose occurrence was skipped because the Family's
    invitation came after a stopped reminder's time (#2563): Sent mail says
    why, offers no resend and refuses one on the page (``pk-admin post``
    posts the same form; ``invitation_after_reminder``), and Send again
    leaves it out."""
    harness, path = families
    admin, _ = signed_in()
    first_due = add_reminder(harness)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", Provider())
    with campaign_clock(invitation().current_revision.due_at):
        send_everything(harness, path)
    monkeypatch.setattr(
        family_mail_delivery_tasks, "submit_family", Provider(Status.PERMANENT)
    )
    with campaign_clock(first_due):
        plan()
        prepare_all(harness)
        prepare_each(harness)
        failed = OutboxMessage.objects.filter(purpose="reminder").first()
        single(harness, path, failed.task_id)
        failed.refresh_from_db()
        assert failed.state == "permanent_failure"
        offer = 'name="action" value="retry_failed"'
        page = admin.get(f"/admin/mail/sent/{failed.pk}/").content.decode()
        assert offer in page
        # As planning records a Family that skips the reminder (only a
        # superuser can write it here).
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_schedule_occurrence SET state='skipped',"
                "reason='invitation_after_reminder' WHERE id=%s",
                [failed.semantic_key],
            )
        page = admin.get(f"/admin/mail/sent/{failed.pk}/").content.decode()
        assert escape(str(INVITATION_AFTER_REMINDER_TEXT)) in page
        assert offer not in page
        assert failed.pk not in {
            row["id"] for row in delivery_bulk.candidates("retry_failed")
        }
        response = admin.post(
            f"/admin/mail/sent/{failed.pk}/resolution/",
            {
                "command_id": str(uuid4()),
                "expected_version": str(failed.version),
                "action": "retry_failed",
                "note": "checked",
            },
            HTTP_X_CSRFTOKEN=admin.cookies["pk_admin_csrf"].value,
        )
        assert response.status_code == 409
        assert escape(str(INVITATION_AFTER_REMINDER_TEXT)) in (
            response.content.decode()
        )
    failed.refresh_from_db()
    assert failed.state == "permanent_failure"


def test_the_migrations_check_refuses_the_old_view_and_admits_the_new():
    """0211's DO block fails against 0208's view, and the file runs whole
    again over the installed one."""
    text = MIGRATION.read_text(encoding="utf-8")
    before = MIGRATION.with_name("0208_family_send_stop.sql").read_text("utf-8")
    start = before.index(
        "CREATE OR REPLACE VIEW public.stewardship_delivery_family_recovery AS"
    )
    old = before[start : before.index("FROM reasons;", start) + len("FROM reasons;")]
    assert "invitation_after_reminder" not in old
    acl = text[text.index("SELECT set_config(") : text.index("true);") + len("true);")]
    check = text[text.index("DO $check$") : text.index("$check$;") + len("$check$;")]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(acl)
        cursor.execute(check)  # The installed (new) view passes.
        with (
            pytest.raises(DatabaseError, match="was not replaced"),
            transaction.atomic(),
        ):
            cursor.execute(old)
            cursor.execute(check)
        # Over the old view, as an upgrade installs it, and again.
        cursor.execute(old)
        cursor.execute(text)
        cursor.execute(text)
        cursor.execute(check)
        # 0294 (#4145) replaced the view again: keep that one installed.
        transaction.set_rollback(True)


def owed_by(harness, definition, families_of):
    """The Families owed reminder ``definition``'s resend now, by planning's
    test, checked against the counts' (``RESEND_CUTOFF_SQL``) and the resume
    plan's (Production, paused). ``families_of`` are those with no reminder
    delivered yet. Returns them and the cutoff."""
    campaign = harness.campaign
    campaign.refresh_from_db()
    cycle = campaign.production_cycle
    definitions = list(
        ScheduleDefinition.objects.select_related("current_revision").filter(
            campaign=campaign, current_revision__isnull=False
        )
    )
    cutoff = resend_cutoffs(definitions, "production", cycle)[definition.pk]
    # The logins that plan read the same time and the same Families.
    for service in (ServiceRole.SCHEDULER, ServiceRole.WORKER):
        with task_login(service, exact=True):
            read = resend_cutoffs(definitions, "production", cycle)
            invited = {
                family: planning._invited_before(
                    definitions, "production", f"family:{family}", cutoff
                )
                for family in families_of
            }
        assert read[definition.pk] == cutoff, service
        assert invited == {
            family: planning._invited_before(
                definitions, "production", f"family:{family}", cutoff
            )
            for family in families_of
        }, service
    revision = ScheduleDefinition.objects.get(pk=definition.pk).current_revision_id
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT "
            + RESEND_CUTOFF_SQL.format(
                definition="%(definition)s",
                revision="%(revision)s::uuid",
                mode="'production'",
                cycle="%(cycle)s",
            ),
            {"definition": definition.pk, "revision": revision, "cycle": cycle},
        )
        assert cursor.fetchone()[0] == cutoff
    owed = {
        family
        for family in families_of
        if planning._invited_before(
            definitions, "production", f"family:{family}", cutoff
        )
    }
    assert send_rest_offer.owed_afresh(
        campaign.pk, definition.pk, "reminder", "production", cycle
    ) == len(owed)
    planned = {
        family
        for (family, row), value in recovery_rows().items()
        if row == definition.pk and value[:2] == ("", "selected")
    }
    assert planned == owed
    return owed, cutoff


def test_a_reminder_stopped_redated_and_stopped_again_keeps_its_new_time(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Reminder 1, stopped, then dated later and stopped again after one
    Family got it: its own time is the new one, so its Send to the rest is
    owed to the Families invited late too, in planning, the counts and the
    resume plan alike, and reaches them. Were no revision of it set ahead,
    the earliest stopped one's time would decide."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    provider = Provider()
    invited, reminded, later = stopped_twice(harness, path, monkeypatch, provider)
    first = reminder()
    original = first.current_revision.due_at
    with campaign_clock(later):
        send_rest(admin, harness, [SKIPPED])
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        stamp_deliveries(later + timedelta(minutes=1))
        receipt = pending_change(
            harness,
            [
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(first.pk),
                    "values": {"date": "2054-10-08"},
                }
            ],
        )
        assert install(harness, receipt.request_id).state == "applied"
        made_at(first, later + timedelta(minutes=1))
    redated = reminder()
    again, second = stopped_after(
        harness,
        path,
        monkeypatch,
        1,
        provider=provider,
        definition=redated,
        at=redated.current_revision.due_at,
    )
    control(harness.campaign, "pause")
    everyone = set(
        OutboxMessage.objects.filter(purpose="initial").values_list(
            "family_id", flat=True
        )
    )
    rest = everyone - reminded - again
    assert len(rest) == EXTRA - 1 and rest - invited
    now = second + timedelta(minutes=1)
    with campaign_clock(now):
        send_rest(admin, harness, [LATE, f"Families who get it: {len(rest)}."])
        made_at(first, now)
        assert owed_by(harness, first, rest) == (rest, redated.current_revision.due_at)
        # Nothing set ahead: the earliest of the two stopped revisions.
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT id,created_at FROM stewardship_schedule_revision "
                "WHERE record_id=%s",
                [first.pk],
            )
            stamps = cursor.fetchall()
            cursor.execute(
                "UPDATE stewardship_schedule_revision SET created_at=%s "
                "WHERE record_id=%s",
                [now, first.pk],
            )
        assert owed_by(harness, first, rest) == (rest & invited, original)
        with unguarded(), connection.cursor() as cursor:
            for revision, created in stamps:
                cursor.execute(
                    "UPDATE stewardship_schedule_revision SET created_at=%s "
                    "WHERE id=%s",
                    [created, revision],
                )
        assert owed_by(harness, first, rest)[0] == rest
        control(harness.campaign, "resume")
    renewed = reminder()
    with campaign_clock(now + timedelta(minutes=1)):
        send_everything(harness, path)
    sent = OutboxMessage.objects.filter(
        semantic_key__in=ScheduleOccurrence.objects.filter(
            revision_id=renewed.current_revision_id
        ).values("pk")
    )
    assert set(sent.values_list("family_id", "state")) == {
        (family, "delivered") for family in rest
    }
    assert_no_reminder_before_its_invitation()


def test_a_redated_reminders_text_edit_keeps_its_new_time(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Reminder 1, stopped and dated later, has its text edited after the new
    time has come: the edit's revision is due at once, but the reminder's
    own time is the new one, so the Families invited late are still owed."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    provider = Provider()
    invited, reminded, later = stopped_twice(harness, path, monkeypatch, provider)
    first = reminder()
    with campaign_clock(later):
        send_rest(admin, harness, [SKIPPED])
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        stamp_deliveries(later + timedelta(minutes=1))
        receipt = pending_change(
            harness,
            [
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(first.pk),
                    "values": {"date": "2054-10-08"},
                }
            ],
        )
        assert install(harness, receipt.request_id).state == "applied"
        made_at(first, later + timedelta(minutes=1))
        redated = reminder()
    with campaign_clock(redated.current_revision.due_at + timedelta(hours=1)):
        document = harness.service.store.active().document()
        template = redated.current_revision.values["template_version"]
        previous = next(
            row for row in document["sections"]["content"] if row["id"] == template
        )
        patch, affected = revision_patch(
            document,
            harness.campaign,
            previous,
            previous["values"] | {"subject": "A corrected subject"},
        )
        assert affected
        receipt = pending_change(harness, patch)
        assert install(harness, receipt.request_id).state == "applied"
    edited = reminder()
    due = redated.current_revision.due_at
    assert edited.current_revision_id != redated.current_revision_id
    assert edited.current_revision.due_at == due
    now = due + timedelta(hours=1)
    made_at(first, now)
    control(harness.campaign, "pause")
    everyone = set(
        OutboxMessage.objects.filter(purpose="initial").values_list(
            "family_id", flat=True
        )
    )
    rest = everyone - reminded
    assert rest - invited
    with campaign_clock(now):
        assert owed_by(harness, first, rest) == (rest, due)


def test_who_was_invited_before_a_stopped_reminders_time(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Every reader agrees who was invited before the reminder's own time: a
    Family invited exactly then was not, one invited a second earlier was,
    and so was one a restore review assumed invited."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    provider = Provider()
    invited, reminded, later = stopped_twice(harness, path, monkeypatch, provider)
    first = reminder()
    original = first.current_revision.due_at
    with campaign_clock(later):
        send_rest(admin, harness, [SKIPPED])
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        stamp_deliveries(later + timedelta(minutes=1))
    control(harness.campaign, "pause")
    now = later + timedelta(minutes=2)
    everyone = set(
        OutboxMessage.objects.filter(purpose="initial").values_list(
            "family_id", flat=True
        )
    )
    exactly, before, assumed, *_ = sorted(everyone - invited)
    with campaign_clock(now):
        send_rest(admin, harness, [LATE])
        made_at(first, now)
        rest = everyone - reminded
        assert owed_by(harness, first, rest) == (invited - reminded, original)
        for family, instant in (
            (exactly, original),
            (before, original - timedelta(seconds=1)),
        ):
            with unguarded(), connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE stewardship_schedule_fulfillment SET created_at=%s "
                    "WHERE definition_id=%s AND target=%s",
                    [instant, invitation().pk, f"family:{family}"],
                )
        with unguarded():
            RestoreDeliveryHold.objects.create(
                restore_id=uuid4(),
                definition=invitation(),
                mode="production",
                target=f"family:{assumed}",
                slot="once",
                backup_at=original,
                window_start=original,
                window_end=now,
                discovery="inventory",
                state="assumed_delivered",
                actor_id=uuid4(),
                correlation_id=uuid4(),
            )
        assert owed_by(harness, first, rest)[0] == (
            invited - reminded | {before, assumed}
        )


def test_dispatch_cancels_a_prepared_reminder_the_family_skips(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A stopped reminder's resend prepared for every Family (as if it were
    not yet known to be one): at dispatch, planning cancels the prepared
    emails of the Families invited late, unsent, with the reason, and the
    Family invited before its time gets its own."""
    harness, path = families
    admin, _ = signed_in()
    provider = Provider()
    invited, reminded, later = stopped_twice(harness, path, monkeypatch, provider)
    first = reminder()
    with campaign_clock(later):
        send_rest(admin, harness, [SKIPPED])
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        stamp_deliveries(later + timedelta(minutes=1))
    now = later + timedelta(minutes=2)
    sent = len(provider.calls)
    with campaign_clock(now):
        send_rest(admin, harness, [LATE])
        renewed = reminder()
        # Not stamped yet, so it reads as set ahead and everyone is owed it.
        plan()
        prepare_all(harness)
        prepare_each(harness)
        mine = OutboxMessage.objects.filter(
            semantic_key__in=ScheduleOccurrence.objects.filter(
                revision_id=renewed.current_revision_id
            ).values("pk")
        )
        assert mine.count() == EXTRA and len(provider.calls) == sent
        made_at(first, now)
        for message in mine:
            single(harness, path, message.task_id)
    other = next(iter(invited - reminded))
    assert len(provider.calls) == sent + 1
    for message in mine.all():
        occurrence = ScheduleOccurrence.objects.get(pk=message.semantic_key)
        if message.family_id == other:
            assert message.state == "delivered"
        else:
            assert (message.state, message.action, message.reason) == (
                "cancelled",
                "cancel_unsent",
                "invitation_after_reminder",
            )
            assert (occurrence.state, occurrence.reason) == (
                "skipped",
                "invitation_after_reminder",
            )
    assert_no_reminder_before_its_invitation()


@pytest.mark.parametrize("settled", ["tried again", "stopped", "uncertain"])
def test_a_reminder_held_behind_an_unsettled_one_lets_its_send_finish(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    settled,
):
    """One Family's reminder 1 failed before it was sent, or is not sure it
    arrived, so planning holds its reminder 2 (#3920). Reminder 2's send ends
    all the same: that Family counts as held, and the panel shows the failed
    reminder 1 again, with Stop this send. Once reminder 1 is tried again,
    stopped or settled, reminder 2 is remaining again and goes out."""
    harness, path = families
    browser, _ = signed_in()
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    first_due = add_reminder(harness)
    second_due = add_second_reminder(harness, "2054-10-06")
    first, second = reminder(0), reminder(1)
    everyone = EXTRA + 1

    def shown():
        """The send that the panel shows."""
        return read_send(harness.campaign.pk, "testing", 0, _now())

    def later_reminder():
        """Reminder 2's sent, held and remaining emails."""
        counts = count_send(
            harness.campaign.pk,
            second.pk,
            second.current_revision_id,
            "reminder",
            "testing",
            0,
            _now(),
        )
        return counts.sent, counts.waiting, counts.remaining

    def statements():
        """How many statements finding the panel's send takes."""
        with CaptureQueriesContext(connection) as queries:
            shown()
        return len(queries)

    with campaign_clock(invitation().current_revision.due_at):
        send_everything(harness, path)
    with campaign_clock(first_due):
        plan()
        healthy = statements()
        prepare_each(harness)
        if settled == "uncertain":
            last = len(provider.calls) + everyone

            def lose_the_last(calls):
                """Answer reminder 1's last email with an uncertain result."""
                provider.status = Status.UNKNOWN if calls == last else Status.ACCEPTED

            provider.on_call = lose_the_last
        else:
            end_run(reminder_emails(first).first().pk)
        send_all(harness, path)
    unsettled = reminder_emails(first).exclude(state="delivered").get()
    with campaign_clock(second_due):
        plan()
        assert shown().definition_id == second.pk
        # The rest of reminder 2 is under way as before; one Family is held.
        assert later_reminder() == (0, 1, everyone - 1)
        # Finding the held one takes no statement of its own.
        assert statements() == healthy
        prepare_each(harness)
        send_all(harness, path)
        plan()
        assert later_reminder() == (everyone - 1, 1, 0)
        page = browser.get(PAGE).content.decode()
        assert "No Family email send is in progress right now" in page
        assert "In progress: watch it live" not in browser.get(HISTORY).content.decode()
        if settled == "uncertain":
            # Nothing of reminder 1 can be stopped: the last send is summed up.
            assert shown().definition_id == second.pk
            assert "1 held behind an earlier email." in page
            assert 'value="stop_preview"' not in page
            resolve(harness, administrator(), unsettled, "accept")
        else:
            assert (shown().definition_id, shown().stuck) == (first.pk, 1)
            assert "1 email failed before it was sent." in page
            assert 'value="stop_preview"' in page
            preview = post(browser, action="stop_preview").content.decode()
            assert "data-stop-preview" in preview
            if settled == "stopped":
                stop(harness.campaign, definition=first)
            else:
                resolve(harness, administrator(), unsettled, "retry_unsent")
        # Not held any more, though reminder 1 may first have to go out.
        assert shown().definition_id == second.pk
        assert later_reminder() == (everyone - 1, 0, 1)
        if settled == "tried again":
            # Both reminders are due, so the later one replaces reminder 1; a
            # batch leaves that to the per-task path.
            runs = TaskRun.objects.filter(root_id=unsettled.task_id)
            single(harness, path, runs.latest("retry_sequence").pk)
            unsettled.refresh_from_db()
            assert unsettled.state == "cancelled"
        send_everything(harness, path)
        assert later_reminder() == (everyone, 0, 0)
        assert shown().definition_id == second.pk and not shown().stoppable
        assert "Last send:" in browser.get(PAGE).content.decode()
