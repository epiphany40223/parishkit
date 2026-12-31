"""Whether any address of a Family has a delivered email, and what comes next (#3743).

A mail service usually accepts an email for a bad outside address and sends
the bounce later, so the email stays Delivered after an Administrator reports
it (#806). When every address it went to bounced or refused it, nobody has it,
and it is never sent again: its fulfillment still stands. These reads let the
Mail message and Refused address pages say so, and say which reminder reaches
the Family next. An address reported or refused on one email is in doubt for
the Family's other emails to it as well, since staff report a bounce once.
Where a page can't be sure, it says so. ``cancelled_next`` answers the same
question for an invitation or reminder that was cancelled because the Family
was missing, or had no usable address (#4056), and ``failed_next`` for an
invitation that failed (#4451). These functions only read; planning
(``campaigns.family_schedule_planning.plan_family``) decides what is sent, and
``next_email`` follows its rules.
"""

from django.db.models import OuterRef, Subquery

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.deliverability_recovery import (
    UNREACHABLE,
    recovery_event,
    reminder_can_return,
)
from parishkit.stewardship.campaigns.family_schedule_planning import (
    PREPARE_AHEAD,
    _invited_before,
)
from parishkit.stewardship.campaigns.family_send_stop import (
    message_send_stopped,
    resend_cutoffs,
    stopped_definitions,
)
from parishkit.stewardship.campaigns.models import Campaign, RestoreDeliveryHold
from parishkit.stewardship.campaigns.restore_review import overtaken_reminders
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.schedule_recovery import LATER_REMINDER
from parishkit.stewardship.source.workgroups import excluded_duids

from .delivery_metadata import FIELDS
from .delivery_reads import email_recipients, reported_bounces
from .outbox_models import OutboxEvent, OutboxMessage
from .recipient_models import RecipientRefusal, RecipientRefusalResolution

# What an attempt or its follow-up recorded for an address that does not have
# the email, and for one that may still get it or may have it.
WITHOUT = frozenset({"refused_for_now", "refused_permanently", "not_delivered"})
UNSETTLED = frozenset({"retrying", "retry_unknown"})
# The ``next_email`` states in which the Family needs its code, unless an
# earlier email reached it.
NEEDS_CODE = frozenset({"unsure", "held", "reminder", "due", "none"})


def who_has_it(recipients, reported):
    """Whether an address of a delivered email has it: some, trying or none.

    ``recipients`` is ``email_recipients``' answer and ``reported`` the
    email's reported bounces, cleared or not: clearing one, or correcting the
    address, does not bring the email. Given ``in_doubt``'s rows instead, it
    answers whether an address that nothing speaks against has the email.
    ``trying`` means that no address is known to have it but one is still
    being tried, or may have it. An address with no recorded outcome, or an
    uncertain one, counts as having it, since the email is Delivered.
    """
    bounced = {row["address"] for row in reported}
    found = {
        "bounced" if address in bounced else recipients["outcomes"].get(address)
        for address in recipients["routed"]
    }
    if not found or found - WITHOUT - UNSETTLED - {"bounced"}:
        return "some"
    return "trying" if found & UNSETTLED else "none"


def family_refusals(family_duid):
    """Every refusal and bounce report of a Family's addresses, on any email.

    Each has its ``address`` and ``kind``, and ``verified_at``, when an
    Administrator cleared it, else None. One that ParishSoft's correction
    resolved stays None: the old address is as bad as it was.
    """
    cleared = RecipientRefusalResolution.objects.filter(
        refusal_id=OuterRef("pk"), reason="verified_admin"
    )
    return list(
        RecipientRefusal.objects.filter(family_duid=family_duid)
        .annotate(verified_at=Subquery(cleared.values("created_at")[:1]))
        .values("address", "kind", "verified_at")
    )


def in_doubt(refusals, finished_at):
    """The ``family_refusals`` that speak against an email delivered then.

    Not those that an Administrator cleared before it: the mailbox was
    checked, and worked, by the time that the email went out.
    """
    return [
        row
        for row in refusals
        if row["verified_at"] is None or row["verified_at"] >= finished_at
    ]


def choose_reminder(due_times, *, now, ends_at):
    """Which of a Family's unsent reminders reaches it next: (state, due time).

    ``due_times`` are those of the reminders still owed to it. One whose time
    has passed waits until the Family can be emailed (``due``): planning makes
    it then, or makes it again if it was skipped meanwhile (#4056).
    """
    open_times = sorted(due for due in due_times if due < ends_at)
    if any(due <= now for due in open_times):
        return "due", None
    return ("reminder", open_times[0]) if open_times else ("none", None)


def _owed_reminders(campaign, family):
    """The due times of the reminders planning may still send ``family``.

    Leaves out, as planning does, a stopped send, a stopped reminder's resend
    that the Family skips, a reminder of which a later one reached the Family or
    may have (#4145), a reminder already sent, held after a restore, or
    skipped and not to be made again (``reminder_can_return``), and every
    reminder of a No-reminders WorkGroup Family.
    """
    if family.family_duid in excluded_duids(campaign.active_configuration.values):
        return []
    definitions = list(
        ScheduleDefinition.objects.select_related("current_revision").filter(
            campaign_id=campaign.pk,
            current_revision__isnull=False,
            kind__in=("initial", "reminder"),
        )
    )
    mode, cycle = "production", campaign.production_cycle
    target = f"family:{family.pk}"
    slots = dict(definition__in=definitions, mode=mode, target=target, slot="once")
    gone = stopped_definitions(definitions, mode, cycle)
    gone |= {
        definition
        for definition, cutoff in resend_cutoffs(definitions, mode, cycle).items()
        if not _invited_before(definitions, mode, target, cutoff)
    }
    reminders = [row for row in definitions if row.kind == "reminder"]
    gone |= overtaken_reminders(reminders, mode, target, cycle)
    gone |= set(
        ScheduleFulfillment.objects.filter(**slots).values_list(
            "definition_id", flat=True
        )
    )
    gone |= set(
        RestoreDeliveryHold.objects.filter(
            **slots, state__in=("unreviewed", "assumed_delivered")
        ).values_list("definition_id", flat=True)
    )
    # Each reminder's newest attempt at its current version.
    newest = (
        ScheduleOccurrence.objects.select_related("definition")
        .filter(
            **slots,
            production_cycle=cycle,
            revision_id__in=[row.current_revision_id for row in definitions],
        )
        .order_by("definition_id", "-recovery_generation")
        .distinct("definition_id")
    )
    gone |= {
        row.definition_id
        for row in newest
        if row.state not in ("pending", "running")
        and not (
            row.definition.kind == "reminder"
            and (
                not family.email_deliverable
                or recovery_event(row, family.pk) is not None
            )
            and reminder_can_return(
                row,
                definitions,
                soon=_now() + PREPARE_AHEAD,
                invited_before=lambda due: _invited_before(
                    definitions, mode, target, due
                ),
            )
        )
    }
    return [
        row.current_revision.due_at
        for row in definitions
        if row.kind == "reminder" and row.pk not in gone
    ]


def _other_email(message, actor_id, refusals, **when):
    """When another invitation or reminder reached the Family, or None.

    ``when`` limits the emails looked at by their ``finished_at``; the newest
    that counts is taken. It counts only when it went to an address that no
    refusal or report on any email speaks against (``in_doubt``): staff who
    report a bounce on the invitation can't report it on the reminder too.
    """
    others = (
        OutboxMessage.objects.filter(
            family_id=message["family_id"],
            mode="production",
            purpose__in=("initial", "reminder"),
            state="delivered",
            **when,
        )
        .exclude(pk=message["id"])
        .order_by("-finished_at")
        .values_list("pk", "finished_at")
    )
    for message_id, finished_at in others:
        recipients = email_recipients(message_id, actor_id, "delivered")
        if recipients and (
            who_has_it(recipients, in_doubt(refusals, finished_at)) == "some"
        ):
            return finished_at
    return None


def _unsettled_email(family):
    """The id of a Production email to ``family`` not sure it arrived, or None.

    While there is one, dispatch holds every other email of the Family
    (``family_mail_dispatch``), so no reminder can be promised.
    """
    return (
        OutboxMessage.objects.filter(
            family_id=family.pk, mode="production", state="delivery_unknown"
        )
        .order_by("created_at", "id")
        .values_list("pk", flat=True)
        .first()
    )


def _held_kinds(family):
    """The kinds of the Family's emails that a restore holds undecided.

    An undecided invitation holds back every reminder; an undecided reminder
    can still be sent from Held emails.
    """
    return set(
        RestoreDeliveryHold.objects.filter(
            definition__campaign_id=family.campaign_id,
            mode="production",
            target=f"family:{family.pk}",
            state="unreviewed",
        ).values_list("definition__kind", flat=True)
    )


def next_email(message, actor_id, refusals):
    """What email the Family gets next, when an email may have reached nobody.

    ``state`` is the first that applies: ``answered`` (no reminder goes to
    it), ``later`` (a later email reached it, at ``at``), ``closed`` (the
    campaign sends no invitations or reminders now), ``left`` (the Family is
    no longer in the campaign), ``unsure`` (no reminder goes to it until the
    email ``unsettled`` is settled), ``held`` (a restore's undecided email
    keeps its reminders back), else ``choose_reminder``'s, with the
    reminder's time ``at``. ``earlier`` is when an earlier email reached the
    Family, or None. ``deliverable`` says the Family has a usable address now,
    ``eligible`` that ParishSoft has any address for it, ``paused`` that
    campaign email waits to be resumed, and ``needs_code`` that the Family may
    lack its code.
    """
    family = FamilyCampaign.objects.get(pk=message["family_id"])
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=message["campaign_id"]
    )
    runtime = SystemConfiguration.objects.values("mode", "current_campaign_id").first()
    now, at, unsettled, earlier = _now(), None, None, None
    sent = message["finished_at"]
    if family.effective_submission_id is not None:
        state = "answered"
    elif at := _other_email(message, actor_id, refusals, finished_at__gt=sent):
        state = "later"
    elif (
        runtime is None
        or runtime["mode"] != "production"
        or runtime["current_campaign_id"] != campaign.pk
        or campaign.state not in {"scheduled", "active"}
        or now >= campaign.active_configuration.ends_at
    ):
        state = "closed"
    elif not family.active:
        state = "left"
    elif unsettled := _unsettled_email(family):
        state = "unsure"
    else:
        state, at = choose_reminder(
            _owed_reminders(campaign, family),
            now=now,
            ends_at=campaign.active_configuration.ends_at,
        )
        held = _held_kinds(family)
        if "initial" in held or (held and state == "none"):
            state, at = "held", None
    if state in NEEDS_CODE:
        earlier = _other_email(message, actor_id, refusals, finished_at__lt=sent)
    return dict(
        state=state,
        at=at,
        earlier=earlier,
        unsettled=unsettled,
        deliverable=family.email_deliverable,
        eligible=family.email_eligible,
        paused=campaign.delivery_paused and state in {"reminder", "due"},
        needs_code=state in NEEDS_CODE and earlier is None,
    )


def _made_again(occurrence):
    """The newest email of ``occurrence``'s send to its Family made after it.

    A new one follows once the Family can be emailed again, and a
    change of a send's text or time makes its emails anew. One that ended
    without an email of its own doesn't count.
    """
    return (
        ScheduleOccurrence.objects.filter(
            definition_id=occurrence.definition_id,
            mode=occurrence.mode,
            target=occurrence.target,
            slot=occurrence.slot,
            created_at__gt=occurrence.created_at,
        )
        .exclude(state__in=("skipped", "coalesced"))
        .order_by("-created_at", "-id")
        .first()
    )


def _invited(campaign, family):
    """Whether the Family's invitation reached it, as planning reads it."""
    initial = list(
        ScheduleDefinition.objects.filter(
            campaign_id=campaign, kind="initial", current_revision__isnull=False
        )
    )
    return _invited_before(initial, "production", f"family:{family.pk}", _now())


def cancelled_next(message, actor_id):
    """What comes next for a Family whose invitation or reminder was cancelled
    because it was missing or had no usable address, else None (#4056).

    A reminder cancelled because a later one had reached the Family, or may have
    (#4145), has only its ``reason``, in Testing too: nothing comes next.
    Otherwise ``reason`` is why it was cancelled, beside ``_follows``' answer.
    """
    if message["state"] != "cancelled" or message["purpose"] not in (
        "initial",
        "reminder",
    ):
        return None
    occurrence = ScheduleOccurrence.objects.filter(outbox_id=message["id"]).first()
    if occurrence is not None and occurrence.reason == LATER_REMINDER:
        return dict(reason=LATER_REMINDER)
    if (
        occurrence is None
        or message["mode"] != "production"
        or occurrence.reason not in UNREACHABLE
    ):
        return None
    return _follows(message, occurrence, actor_id) | dict(reason=occurrence.reason)


def failed_next(message, actor_id):
    """What comes next for a Family whose invitation failed, else None (#4451).

    Planning makes a failed invitation again by itself once the Family can be
    emailed again, as it does a cancelled one, never a failed reminder. So this
    answers while the Family can't be emailed, from its return until planning
    has run (``recovery_event``), and once the new one is made. It is None for
    a Family that could be emailed all along, or whose invitation counts as
    sent (a restore's decision) or was removed: planning makes it no new one.
    It is None too once the Family answered, the campaign ended or the send was
    stopped, which the question's own reason says.

    Sending the failed email again may still be offered beside it until the new
    one is made, whose place it then takes, so the Family gets one invitation.
    Afterwards only the newest can be sent again (``MESSAGE_REMADE_SQL``, #4454).
    """
    if (
        message["state"] != "permanent_failure"
        or message["purpose"] != "initial"
        or message["mode"] != "production"
    ):
        return None
    occurrence = ScheduleOccurrence.objects.filter(
        outbox_id=message["id"],
        state="failed",
        definition__current_revision__isnull=False,
    ).first()
    if occurrence is None:
        return None
    if _made_again(occurrence) is None:
        family = FamilyCampaign.objects.get(pk=message["family_id"])
        reachable = family.active and family.email_eligible and family.email_deliverable
        if _invited(message["campaign_id"], family) or (
            reachable and recovery_event(occurrence, family.pk) is None
        ):
            return None
    found = _follows(message, occurrence, actor_id)
    return None if found["state"] in {"answered", "closed", "stopped"} else found


def _follows(message, occurrence, actor_id):
    """What comes next after an invitation or reminder, of ``occurrence``, that
    ended unsent because its Family could not be emailed.

    ``state`` is ``answered``, ``again`` (the email was made again, as
    ``message``, or is being made while that is None), ``later``, ``closed``,
    ``unsure`` or ``held`` as in ``next_email``; ``stopped`` (an invitation
    whose send was stopped); ``invitation`` (it still needs its invitation,
    which planning makes again by itself); else the next reminder's, as
    ``choose_reminder`` gives it. ``active`` says the Family is in the campaign
    now; while it isn't, its code opens nothing, so ``needs_code`` is False.
    """
    found = next_email(
        message, actor_id, family_refusals(message["family__family_duid"])
    )
    family = FamilyCampaign.objects.get(pk=message["family_id"])
    found |= dict(active=family.active, message=None)
    again = _made_again(occurrence)
    if found["state"] == "answered":
        return found
    if again is not None:
        return found | dict(
            state="again", message=again.outbox_id, needs_code=False, paused=False
        )
    if found["state"] in {"later", "closed", "unsure", "held"}:
        return found
    invitation = message["purpose"] == "initial"
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=message["campaign_id"]
    )
    if invitation and message_send_stopped(message["id"]):
        found |= dict(state="stopped", at=None)
    elif invitation or not _invited(campaign.pk, family):
        found |= dict(state="invitation", at=None)
    elif not family.active:
        # A reminder that falls due meanwhile waits for it to come back.
        state, at = choose_reminder(
            _owed_reminders(campaign, family),
            now=_now(),
            ends_at=campaign.active_configuration.ends_at,
        )
        found |= dict(state=state, at=at)
    return found | dict(
        paused=campaign.delivery_paused
        and found["state"] in {"invitation", "reminder", "due"},
        needs_code=family.active
        and found["earlier"] is None
        and (found["needs_code"] or found["state"] == "stopped")
        and not (found["state"] == "invitation" and family.email_deliverable),
    )


def _tried_before(message):
    """Whether an earlier try of a delivered email was not sure to arrive.

    It may have gone to other addresses than the newest try, whose addresses
    are the only ones the page can read.
    """
    return OutboxEvent.objects.filter(
        message_id=message["id"],
        state="delivery_unknown",
        attempt__lt=message["attempt"],
    ).exists()


def unreached(message, recipients, reported, actor_id):
    """What a page says unless an address has a delivered email, else None.

    Only a delivered Production Family email can have reported bounces.
    ``has`` is ``none``; ``trying`` when an address is still being tried or
    may have it (``who_has_it``, or an earlier try not sure to arrive); or
    ``doubt`` when its own reports leave an address that has it, but each such
    address was reported or refused on another email of the Family.
    ``doubted`` says an Administrator cleared one of the bounce reports this
    rests on, which may have been made in error, and ``next`` is
    ``next_email``'s answer. ``recipients`` is None when their read was
    refused; the page's final authority recheck then refuses the whole answer.
    """
    if (
        recipients is None
        or message["mode"] != "production"
        or message["state"] != "delivered"
        or message["family_id"] is None
    ):
        return None
    refusals = family_refusals(message["family__family_duid"])
    has = who_has_it(recipients, reported)
    doubted = any(row["verified"] for row in reported)
    if has == "none" and _tried_before(message):
        has = "trying"
    elif has == "some":
        against = in_doubt(refusals, message["finished_at"])
        if who_has_it(recipients, against) == "some":
            return None
        has = "doubt"
        doubted = any(
            row["kind"] == "reported_bounce"
            and row["verified_at"] is not None
            and row["address"] in recipients["routed"]
            for row in against
        )
    return dict(has=has, doubted=doubted, next=next_email(message, actor_id, refusals))


def refusal_unreached(message_id, actor_id):
    """``unreached`` for the email that recorded a refusal, by its id."""
    message = OutboxMessage.objects.filter(pk=message_id).values(*FIELDS).first()
    if message is None:
        return None
    return unreached(
        message,
        email_recipients(message_id, actor_id, message["state"]),
        reported_bounces(message_id),
        actor_id,
    )
