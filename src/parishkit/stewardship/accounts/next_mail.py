"""The next Family email that the applied mail schedules send, by its own moment.

Home names it (admin-portal spec, "Home page"), and so do Confirm Production
and Production activation for the invitation (#4019), which would otherwise
leave a small parish expecting the emails the moment it confirms. While mail
is paused, Home and Production activation say that it waits (#4146).
"""

from django.db.models import Exists, F, OuterRef, Q

from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
from parishkit.stewardship.campaigns.models import ScheduleRevision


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

    Returns ``{"kind", "due_at", "held"}``; ``held`` is None without a pause,
    else "ahead" or, once the send is due, "overdue"; for that invitation it is
    "go_live". One query each way.
    """
    rows = ScheduleRevision.objects.filter(
        configuration_id=version_id, campaign_id=campaign_id, kind__in=kinds
    )
    if paused_at:
        rows = rows.filter(~Exists(_stops()), due_at__gte=paused_at)
    elif unsent:
        # The one invitation is always before the reminders, so it is first.
        rows = rows.filter(Q(due_at__gt=now) | Q(kind="initial"))
    else:
        rows = rows.filter(due_at__gt=now)
    row = rows.order_by("due_at", "record_id").values("kind", "due_at").first()
    if row is None:
        return None
    held = None
    if paused_at:
        held = "ahead" if row["due_at"] > now else "overdue"
    elif row["due_at"] <= now:
        held = "go_live"
    return row | {"held": held}


def unsent_draft(campaign, now):
    """Whether the campaign is a draft that can still go live, by its end.

    No Family has had its emails then: what Testing sent are test copies, and
    going live plans every send anew (background-processing spec).
    """
    return campaign.state == "draft" and now < campaign.active_configuration.ends_at


def planned_invitation(campaign_id, now, *, paused_at=None):
    """The invitation's send as ``next_family_mail`` gives it, or None.

    None once it is due, unless a pause holds it: the counts of the emails
    due at once say it then. None too while mail is paused and it is stopped.
    """
    from .runtime_models import SystemConfiguration

    applied = SystemConfiguration.objects.values("active_configuration_id")[:1]
    return next_family_mail(
        applied, campaign_id, now, kinds=("initial",), paused_at=paused_at
    )
