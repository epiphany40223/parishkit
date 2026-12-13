"""Send to the rest's offer line (#2546): which stopped send, and its state.

The Mail queue keeps one line below its Family send panel for a stopped
send of the current campaign that has not been sent to the rest, whatever
send the panel shows, so the texts that point at Send to the rest (the
stop's caution, the Held definition, the About text and Sent mail's
``send_stopped`` reason) never point at a control that is not there. When
several are stopped it names the one ``read_offer`` picks (``TIERS``), so a
send that can't be acted on never hides one that can.
``read_offer`` reads it in the panel's own lock-free snapshot, and Send to
the rest's preview reads the same send through it under the work lock
(``family_send_rest_commands``). Every statement reads rows the web login
already reads (``runtime_grants``). See the background-processing spec,
"Sending a stopped send to the rest" ("Which send"), and the admin-portal
spec, "Send to the rest".
"""

import json
from dataclasses import dataclass, replace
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
# Every stopped send whose revision is still its schedule's current one
# (so not yet sent to the rest, nor replaced by another change): at most
# one per schedule, since a stop names its revision. Each with its
# revision's due time and values, the stop's time and actor, and an
# unfinished configuration request naming the schedule (not yet applied,
# failed or cancelled), its own Send to the rest first, then a Pages and
# emails change, else the newest: its id, time and actor, whether it is a
# Send to the rest (it carries REST_EVENT) and whether it changes an
# email's text (a Pages and emails change, which switches every schedule
# sending that email, so it names this one too), and the revision first
# stopped (the stop's own, or for a stop carried across a change to the
# email, #2553, the one it was first made on). The request scan reads
# the few requests a deployment makes; the event lookup reads REST_EVENT's
# rows by type. In the order
# the offer prefers within a tier: the invitation first (a Family's
# reminders are held behind its stopped invitation), then the most
# recently stopped.
_STOPPED = (
    "SELECT x.definition_id, d.kind, x.revision_id, r.due_at, r.values, "
    "x.created_at, x.actor_id, p.id, p.created_at, p.actor_id, p.rest, "
    "p.email, coalesce((x.impact->>'stopped_revision')::uuid, x.revision_id) "
    "FROM stewardship_family_send_stop x "
    "JOIN stewardship_schedule_definition d ON d.id=x.definition_id "
    "AND d.current_revision_id=x.revision_id "
    "JOIN stewardship_schedule_revision r ON r.id=x.revision_id "
    "LEFT JOIN LATERAL (SELECT q.id, q.created_at, q.actor_id, "
    "EXISTS (SELECT 1 FROM stewardship_audit_event a "
    "WHERE a.event_type='" + REST_EVENT + "' AND a.subject_id=q.id) AS rest, "
    "q.patch @> jsonb_build_array(jsonb_build_object('section','content')) "
    "AS email "
    "FROM stewardship_config_request q "
    "WHERE q.patch @> jsonb_build_array(jsonb_build_object("
    "'section','schedules','id',x.definition_id::text)) "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_config_checkpoint c "
    "WHERE c.request_id=q.id AND c.state IN ('applied','failed','cancelled')) "
    "ORDER BY rest DESC, email DESC, q.created_at DESC, q.id DESC LIMIT 1) p "
    "ON true "
    "WHERE x.campaign_id=%(campaign)s AND x.mode=%(mode)s "
    "AND x.production_cycle=%(cycle)s AND d.kind IN ('initial','reminder') "
    "AND " + IN_FORCE_SQL.format(x="x") + " "
    "ORDER BY d.kind='initial' DESC, x.created_at DESC, x.id DESC"
)
# The offer's tiers, best first (background-processing spec, "Which
# send"): a send that can be sent to the rest now; one waiting for
# something else to finish or be resolved; one with nobody left; an
# invitation in the campaign's first minute, which can't move a minute
# earlier (#2563). A send in a later tier never hides one in an earlier
# tier.
TIERS = {
    "ready": 0,
    "pending": 1,
    "changing": 1,
    "notdue": 1,
    "sending": 1,
    "unknown": 1,
    "nobody": 2,
    "rule": 3,
}


@dataclass(frozen=True)
class RestOffer:
    """The stopped send the offer line names, and what it can do now.

    The send is one revision (``revision_id``) of one invitation or
    reminder schedule (``definition_id``, ``kind``) in ``mode`` and
    ``cycle``, due at ``due_at`` with its saved ``values`` (its campaign
    date, time and email), stopped at ``stopped_at`` by ``stopped_by``.
    ``early`` says ``due_at`` is still to come on the campaign clock.
    ``counts`` is its ``SendCounts``: ``sent`` Families got it, and
    ``remaining`` emails are still going out and ``uncertain`` not sure
    they arrived. ``families`` is how many Families a new send would be
    owed now (None while that cannot be known). ``send_at`` is the time
    Send to the rest would give it, and ``rule`` whether that time is
    before the campaign's start (an invitation in its first minute, #2563),
    which the campaign's rules refuse. ``request_id``
    names an unfinished configuration request naming the schedule, made at
    ``requested_at`` by ``requested_by``; ``own`` says it is a Send to the
    rest, and ``changes_email`` that it changes the text of an email (a
    Pages and emails change). ``stopped_revision`` is the revision first
    stopped: ``revision_id`` itself, or, when a change to the email carried
    the stop to this revision (#2553), the revision the Families were
    emailed from before the stop, whose counts say who got it.

    ``read_offer`` reads ``counts`` and ``families`` only as far as the
    state needs them (``counted`` says how far: 0 none, 1 the counts, 2
    both), unless asked for all of them; what it did not read is None.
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
    changes_email: bool = False
    early: bool = False
    counted: int = 2
    stopped_revision: UUID | None = None

    @property
    def template_id(self):
        """The email record the schedule sends (its ``template_version``)."""
        return self.values.get("template_version")

    @property
    def state(self):
        """What the line says, the first that applies (admin-portal spec,
        "Send to the rest"): ``pending`` (its own change is being applied),
        ``changing`` (another change to the schedule waits), ``notdue``
        (its send time is still to come), ``sending``, ``unknown``,
        ``nobody``, ``rule`` or ``ready``. The first three need no counts,
        and ``sending`` and ``unknown`` no Families."""
        if self.request_id is not None:
            return "pending" if self.own else "changing"
        if self.early:
            return "notdue"
        if self.counts.remaining:
            return "sending"
        if self.counts.uncertain:
            return "unknown"
        if self.families == 0:
            return "nobody"
        if self.rule:
            return "rule"
        return "ready"


def send_time(now, zone, saved, kind="reminder", due_at=None):
    """The new send time's civil date and time for a ``kind`` schedule
    saved as ``saved`` and stopped at its revision due at ``due_at``.

    An invitation keeps its time, one minute earlier (#2563): one minute
    before ``due_at``, subtracted from the instant (UTC arithmetic) and
    then written in the campaign's ``zone``. So it stays before every
    reminder, the written date and time always differ from the saved ones
    (a new revision), 3:00 AM just after a spring-forward gap becomes
    1:59 AM (never the nonexistent 2:59 AM), and a time at the end of a
    fall-back hour becomes one in that hour, which reads as its first
    occurrence, 61 minutes earlier.

    A reminder moves to ``now`` in the campaign's ``zone``, to the minute.
    The seconds are dropped, so the time is never in the future. When that
    is the schedule's saved date and time already (stopped and sent to the
    rest in the minute it fell due), it is one minute earlier, so the change
    always makes a new revision. Returns ``(date, time)`` as ISO strings.
    """
    if kind == "initial":
        local = (due_at - timedelta(minutes=1)).astimezone(ZoneInfo(zone))
        return local.date().isoformat(), local.time().isoformat(timespec="seconds")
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


def pick(offers):
    """The offer to name from ``offers``, in ``_STOPPED``'s order, or None.

    The first in the best tier (``TIERS``). ``offers`` may be lazy: it is
    read no further than the first ready one, which no other can beat.
    """
    best = None
    for offer in offers:
        if best is None or TIERS[offer.state] < TIERS[best.state]:
            best = offer
        if TIERS[best.state] == 0:
            break
    return best


def read_offer(campaign, mode, cycle, now, shown=None, full=False):
    """The offer line's stopped send for ``campaign`` in ``mode``, or None.

    None when the campaign no longer sends that email in ``mode`` or no
    stopped send is left to send to the rest. With several, the one
    ``pick`` names. ``shown`` is the panel's own ``SendCounts``, reused
    when it is the same send. Each send is read only as far as its state
    needs (``_read``), so a poll stays cheap however long a stop is kept;
    ``full`` (Send to the rest's preview) then reads the named send's
    counts and Families too. Runs in the caller's transaction: the Mail
    queue's read snapshot, or Send to the rest's work transaction.
    """
    raise RuntimeError("BREAK-3159-02")
    if campaign is None or campaign.state not in SENDING_STATES.get(mode, ()):
        return None
    values = {"campaign": campaign.pk, "mode": mode, "cycle": cycle}
    with connection.cursor() as cursor:
        cursor.execute(_STOPPED, values)
        rows = cursor.fetchall()
    if not rows:
        # Nothing stopped: no further query (the timezone read below).
        return None
    zone = campaign.active_configuration.values["timezone"]
    offers = (_offer(row, mode, cycle, now, zone) for row in rows)
    best = pick(_read(campaign, offer, now, shown) for offer in offers)
    if best is not None and full:
        best = _read(campaign, best, now, shown, full=True)
    return best


def _offer(row, mode, cycle, now, zone):
    """One ``_STOPPED`` row as a ``RestOffer`` with nothing counted yet."""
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
        email,
        first,
    ) = row
    if isinstance(saved, str):
        saved = json.loads(saved)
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
        counts=None,
        families=None,
        send_at=instant(*send_time(now, zone, saved, kind, due_at), zone, now),
        request_id=request,
        requested_at=requested_at,
        requested_by=requested_by,
        own=bool(own),
        changes_email=bool(email),
        early=due_at > now,
        counted=0,
        stopped_revision=first,
    )


def _read(campaign, offer, now, shown, full=False):
    """``offer`` with its counts, Families and rule read as far as its
    state needs them, or all of them when ``full``.

    Being applied, another change waiting and not due yet are decided
    before any count; still going out and not sure they arrived by the
    counts, before the Families; the rule (an invitation whose new time is
    before the campaign's start, #2563) only while some Family is left.
    The counts are the panel's own (``shown``) when it is the panel's send.
    """
    decided = offer.request_id is not None or offer.early
    if offer.counted == 0 and (full or not decided):
        counts = shown
        if shown is None or (shown.definition_id, shown.revision_id) != (
            offer.definition_id,
            offer.revision_id,
        ):
            counts = count_send(
                campaign.pk,
                offer.definition_id,
                offer.revision_id,
                offer.kind,
                offer.mode,
                offer.cycle,
                now,
            )
        offer = replace(offer, counts=counts, counted=1)
    if offer.counted == 1:
        decided = decided or offer.counts.remaining or offer.counts.uncertain
    if offer.counted == 1 and (full or not decided):
        families = owed_afresh(
            campaign.pk, offer.definition_id, offer.kind, offer.mode, offer.cycle
        )
        rule = (
            offer.kind == "initial"
            and families != 0
            and offer.send_at < campaign.active_configuration.starts_at
        )
        offer = replace(offer, families=families, rule=rule, counted=2)
    return offer
