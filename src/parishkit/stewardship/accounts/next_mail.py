"""The next Family email that the applied mail schedules send, by its own moment.

Home names it (admin-portal spec, "Home page"), and so do Confirm Production
and Production activation for the invitation (#4019), which would otherwise
leave a small parish expecting the emails the moment it confirms. While mail
is paused, Home and Production activation say that it waits (#4146), and the
preview of a pause names what it would hold up (#4479).
"""

from django.db.models import Exists, F, OuterRef, Q

from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
from parishkit.stewardship.campaigns.models import ScheduleRevision
from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.jobs.send_progress import read_send, unfinished_preparation


def held_since(campaign):
    """Since when a pause holds a live campaign's mail, or None.

    None for a draft too: going live waits until a Testing pause has ended,
    so that pause never delays the send named here. A closed campaign's held
    Family emails are never sent, so there is nothing to wait for.
    """
    if campaign.delivery_paused and campaign.state in {"scheduled", "active"}:
        return campaign.paused_at
    return None


def _stops():
    """The stops in force of an outer schedule revision's live send.

    Resuming mail sends nothing of a stopped send. A stop names the revision
    its schedule has selected; the applied configuration's own row of an
    unchanged schedule is a later one that is never selected, so the stop is
    compared with the schedule's, as planning does (``family_send_stop``).
    Production only, as ``held_since`` is, where a stop is always in force.
    """
    return FamilySendStop.objects.filter(
        definition_id=OuterRef("record_id"),
        revision_id=F("definition__current_revision_id"),
        mode="production",
        production_cycle=F("campaign__production_cycle"),
    )


def next_family_mail(
    version_id,
    campaign_id,
    now,
    kinds=("initial", "reminder"),
    *,
    paused_at=None,
    unsent=False,
    live=False,
    confirmed_at=None,
):
    """The next send still ahead at ``now``, or None.

    ``version_id`` is the applied configuration version (an id, or a query
    that selects it). ``paused_at`` is ``held_since``'s moment: the pause
    holds every send that fell due from then on, so the first of those that
    nobody stopped is next, though its time may have passed. A send that fell
    due just before the pause can be held in part too; it isn't named, since
    only its counts would tell.

    ``unsent`` says that no Family has had any email yet (``unsent_draft``).
    An invitation whose time has passed is then the next send, before any
    reminder: going live sends it at once, whatever became of its test copies
    (#4455).

    ``live`` says that the campaign is active. Until go-live's mail preparation
    is done no Family email goes out, so its invitation is then the next send,
    before any reminder, due or not, paused or not (#4479).

    ``confirmed_at`` is when going live was confirmed, while its preparation is
    unfinished: a send that was still ahead then stays the next one once due, also
    when a pause began only after its time (#4493).

    Returns ``{"kind", "due_at", "held"}``; ``held`` is None without a pause,
    else "ahead" or, once the send is due, "overdue"; for that invitation it is
    "go_live", and for a send that waits for the preparation "preparing". One
    query each way.
    """
    rows = ScheduleRevision.objects.filter(
        configuration_id=version_id, campaign_id=campaign_id, kind__in=kinds
    )
    fields = ["kind", "due_at"]
    if paused_at:
        ahead = Q(due_at__gte=paused_at)
        if confirmed_at:
            ahead |= Q(due_at__gt=confirmed_at)
        ahead &= ~Exists(_stops())
    elif unsent:
        # The one invitation is always before the reminders, so it is first.
        ahead = Q(due_at__gt=now) | Q(kind="initial")
    else:
        ahead = Q(due_at__gt=confirmed_at or now)
    if live:
        # Asked in this same statement, so Home pays for no query more.
        rows = rows.annotate(preparing=Exists(unfinished_preparation(campaign_id)))
        ahead = Q(ahead, preparing=False) | Q(preparing=True, kind="initial")
        fields.append("preparing")
    row = rows.filter(ahead).order_by("due_at", "record_id").values(*fields).first()
    if row is None:
        return None
    held = None
    if row.pop("preparing", False):
        held = "preparing"
    elif paused_at:
        held = "ahead" if row["due_at"] > now else "overdue"
    elif row["due_at"] <= now:
        held = "preparing" if confirmed_at else "go_live"
    return row | {"held": held}


def unsent_draft(campaign, now):
    """Whether the campaign is a draft that can still go live, by its end.

    No Family has had its emails then: what Testing sent are test copies, and
    going live plans every send anew (background-processing spec).
    """
    return campaign.state == "draft" and now < campaign.active_configuration.ends_at


def _applied():
    """The applied configuration version's id, as a query."""
    from .runtime_models import SystemConfiguration

    return SystemConfiguration.objects.values("active_configuration_id")[:1]


def planned_invitation(campaign_id, now, *, paused_at=None, confirmed_at=None):
    """The invitation's send as ``next_family_mail`` gives it, or None.

    None once it is due, unless a pause holds it: the counts of the emails
    due at once say it then. None too while mail is paused and it is stopped.
    With ``confirmed_at`` it stays once due, if it was ahead at that moment.
    """
    return next_family_mail(
        _applied(),
        campaign_id,
        now,
        kinds=("initial",),
        paused_at=paused_at,
        confirmed_at=confirmed_at,
    )


def held_by_a_pause(campaign, now):
    """The Family mailings that a pause made at ``now`` would hold up, in order.

    While go-live still prepares its mail, the invitation alone. Otherwise the
    due mailing that still has emails to make (``_being_made``), then the next
    one still ahead that nobody stopped. A due mailing whose emails are all
    made isn't named: the unsent ones are in the count the preview shows. None
    is named unless the campaign is live: a Testing pause ends before going
    live, and a closed campaign sends no Family mailing.
    """
    if campaign.state not in {"scheduled", "active"}:
        return []
    ahead = next_family_mail(
        _applied(), campaign.pk, now, paused_at=now, live=campaign.state == "active"
    )
    if ahead and ahead["held"] == "preparing":
        return [ahead]
    return [row for row in (_being_made(campaign, now), ahead) if row]


def _being_made(campaign, now):
    """The due Family mailing in progress with emails not made yet, or None.

    As Mail queue follows it (``read_send``), with ``held`` "making". The count
    of unsent messages holds only the emails already made, so just after the
    mailing's time it can be 0. While the Families are being counted anew,
    only those already planned are known to wait.
    """
    with read_transaction():
        counts = read_send(campaign.pk, "production", campaign.production_cycle, now)
        if counts is None or counts.stopped_at or not counts.unprepared:
            return None
        due_at = ScheduleRevision.objects.values_list("due_at", flat=True).get(
            pk=counts.revision_id
        )
    return {"kind": counts.kind, "due_at": due_at, "held": "making"}
