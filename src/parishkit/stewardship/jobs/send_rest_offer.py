"""Send to the rest's offer line (#2546): which stopped send, and its state.

The Mail queue keeps one line below its Family send panel for the most
recent stopped send of the current campaign that has not been sent to the
rest, whatever send the panel shows, so the texts that point at Send to the
rest (the stop's caution, the Held definition, the About text and Sent
mail's ``send_stopped`` reason) never point at a control that is not there.
``read_offer`` reads it in the panel's own lock-free snapshot, and Send to
the rest's preview reads the same send through it under the work lock
(``family_send_rest_commands``). Every statement reads rows the web login
already reads (``runtime_grants``). See the admin-portal spec, "Send to the
rest".
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from django.db import connection

from parishkit.stewardship.campaigns.family_send_stop import IN_FORCE_SQL

from .send_progress import count_send, owed_afresh

# The campaign states in which each mode sends Family email, as planning
# reads them (send_progress._SCOPE).
SENDING_STATES = {"testing": {"draft"}, "production": {"scheduled", "active"}}
# The event a Send to the rest's configuration request carries (its subject).
REST_EVENT = "family_send_rest_requested"
# The most recent stopped send whose revision is still its schedule's
# current one (so not yet sent to the rest, nor replaced by another change),
# with its revision's due time and values, the stop's time and actor, and
# an unfinished configuration request naming the schedule (not yet
# applied, failed or cancelled), its own Send to the rest first, else the
# newest: its id, time and actor, and whether it is a Send to the rest (it
# carries REST_EVENT) rather than another change,
# such as a Pages and emails change to the email the schedule sends, which
# switches the schedule too. The request scan reads the few requests a
# deployment makes; the event lookup reads REST_EVENT's rows by type.
_STOPPED = (
    "SELECT x.definition_id, d.kind, x.revision_id, r.due_at, r.values, "
    "x.created_at, x.actor_id, p.id, p.created_at, p.actor_id, p.rest "
    "FROM stewardship_family_send_stop x "
    "JOIN stewardship_schedule_definition d ON d.id=x.definition_id "
    "AND d.current_revision_id=x.revision_id "
    "JOIN stewardship_schedule_revision r ON r.id=x.revision_id "
    "LEFT JOIN LATERAL (SELECT q.id, q.created_at, q.actor_id, "
    "EXISTS (SELECT 1 FROM stewardship_audit_event a "
    "WHERE a.event_type='" + REST_EVENT + "' AND a.subject_id=q.id) AS rest "
    "FROM stewardship_config_request q "
    "WHERE q.patch @> jsonb_build_array(jsonb_build_object("
    "'section','schedules','id',x.definition_id::text)) "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_config_checkpoint c "
    "WHERE c.request_id=q.id AND c.state IN ('applied','failed','cancelled')) "
    "ORDER BY rest DESC, q.created_at DESC, q.id DESC LIMIT 1) p ON true "
    "WHERE x.campaign_id=%(campaign)s AND x.mode=%(mode)s "
    "AND x.production_cycle=%(cycle)s AND d.kind IN ('initial','reminder') "
    "AND " + IN_FORCE_SQL.format(x="x") + " "
    "ORDER BY x.created_at DESC, x.id DESC LIMIT 1"
)
# Whether a reminder of the campaign is due at or before %(at)s: an
# invitation sent to the rest then would come after it, which the
# campaign's rules refuse (schedule_forms, "reminder_before_initial").
_REMINDER_DUE = (
    "SELECT EXISTS (SELECT 1 FROM stewardship_schedule_definition d "
    "JOIN stewardship_schedule_revision r ON r.id=d.current_revision_id "
    "WHERE d.campaign_id=%(campaign)s AND d.kind='reminder' "
    "AND r.due_at<=%(at)s)"
)


@dataclass(frozen=True)
class RestOffer:
    """The stopped send the offer line names, and what it can do now.

    The send is one revision (``revision_id``) of one invitation or
    reminder schedule (``definition_id``, ``kind``) in ``mode`` and
    ``cycle``, due at ``due_at`` with its saved ``values`` (its campaign
    date, time and email), stopped at ``stopped_at`` by ``stopped_by``.
    ``counts`` is its ``SendCounts``: ``sent`` Families got it, and
    ``remaining`` emails are still going out and ``uncertain`` not sure
    they arrived. ``families`` is how many Families a new send would be
    owed now (None while that cannot be known). ``send_at`` is the time
    Send to the rest would give it, and ``rule`` whether the
    invitation-before-reminder rule would refuse that time. ``request_id``
    names an unfinished configuration request naming the schedule, made at
    ``requested_at`` by ``requested_by``; ``own`` says it is a Send to the
    rest.
    """

    definition_id: UUID
    revision_id: UUID
    kind: str
    mode: str
    cycle: int
    due_at: datetime
    values: dict
    stopped_at: datetime
    stopped_by: UUID | None
    counts: object
    families: int | None
    send_at: datetime
    rule: bool = False
    request_id: UUID | None = None
    requested_at: datetime | None = None
    requested_by: UUID | None = None
    own: bool = False

    @property
    def template_id(self):
        """The email record the schedule sends (its ``template_version``)."""
        return self.values.get("template_version")

    @property
    def state(self):
        """What the line says, the first that applies (admin-portal spec,
        "Send to the rest"): ``pending`` (its own change is being applied),
        ``changing`` (another change to the schedule waits), ``sending``,
        ``unknown``, ``nobody``, ``rule`` or ``ready``."""
        if self.request_id is not None:
            return "pending" if self.own else "changing"
        if self.counts.remaining:
            return "sending"
        if self.counts.uncertain:
            return "unknown"
        if self.families == 0:
            return "nobody"
        if self.rule:
            return "rule"
        return "ready"


def send_time(now, zone, saved):
    """The new send time's civil date and time for a schedule saved as
    ``saved``: ``now`` in the campaign's ``zone``, to the minute.

    The seconds are dropped, so the time is never in the future. When that
    is the schedule's saved date and time already (stopped and sent to the
    rest in the minute it fell due), it is one minute earlier, so the change
    always makes a new revision. Returns ``(date, time)`` as ISO strings.
    """
    local = now.astimezone(ZoneInfo(zone)).replace(second=0, microsecond=0)
    if (local.date().isoformat(), local.time().isoformat()) == (
        saved.get("date"),
        saved.get("time"),
    ):
        local -= timedelta(minutes=1)
    return local.date().isoformat(), local.time().isoformat(timespec="seconds")


def instant(day, clock, zone, like):
    """The UTC-aware instant of the campaign-local ``day`` and ``clock``,
    in ``like``'s time zone."""
    return (
        datetime.fromisoformat(f"{day}T{clock}")
        .replace(tzinfo=ZoneInfo(zone))
        .astimezone(like.tzinfo)
    )


def read_offer(campaign, mode, cycle, now, shown=None):
    """The offer line's stopped send for ``campaign`` in ``mode``, or None.

    None when the campaign no longer sends that email in ``mode`` or no
    stopped send is left to send to the rest. ``shown`` is the panel's own
    ``SendCounts``, reused when it is the same send. Runs in the caller's
    transaction: the Mail queue's read snapshot, or Send to the rest's work
    transaction.
    """
    if campaign is None or campaign.state not in SENDING_STATES.get(mode, ()):
        return None
    values = {"campaign": campaign.pk, "mode": mode, "cycle": cycle}
    with connection.cursor() as cursor:
        cursor.execute(_STOPPED, values)
        row = cursor.fetchone()
    if row is None:
        return None
    (
        definition,
        kind,
        revision,
        due_at,
        saved,
        stopped_at,
        stopped_by,
        request,
        requested_at,
        requested_by,
        own,
    ) = row
    if isinstance(saved, str):
        saved = json.loads(saved)
    if shown is not None and (shown.definition_id, shown.revision_id) == (
        definition,
        revision,
    ):
        counts = shown
    else:
        counts = count_send(campaign.pk, definition, revision, kind, mode, cycle, now)
    zone = campaign.active_configuration.values["timezone"]
    send_at = instant(*send_time(now, zone, saved), zone, now)
    rule = False
    if kind == "initial":
        with connection.cursor() as cursor:
            cursor.execute(_REMINDER_DUE, {"campaign": campaign.pk, "at": send_at})
            rule = cursor.fetchone()[0]
    return RestOffer(
        definition_id=definition,
        revision_id=revision,
        kind=kind,
        mode=mode,
        cycle=cycle,
        due_at=due_at,
        values=saved,
        stopped_at=stopped_at,
        stopped_by=stopped_by,
        counts=counts,
        families=owed_afresh(campaign.pk, definition, kind, mode, cycle),
        send_at=send_at,
        rule=rule,
        request_id=request,
        requested_at=requested_at,
        requested_by=requested_by,
        own=bool(own),
    )
