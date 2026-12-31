"""Live progress of the Family email send in progress, if any (#413).

A *send* is one revision of one Family schedule definition (the invitation,
or one reminder) of the current campaign, in the current mode and Production
cycle: every Family's occurrence of that revision is one email of the send,
and every Family planning still owes that revision is one more. Moving or
editing a schedule makes a new revision and so a new send; the earlier
revision's emails stay listed on Sent mail but are not part of it.

The panel is a moment-in-time view. A send is *in progress* when it still has
work to do: an email not yet settled (an occurrence not yet prepared, or a
message pending, waiting to retry or being submitted), or a Family planning
still owes it (its revision is the schedule's current one and is due, and
planning can still create it), or a total that cannot be known yet. Settled
emails (sent, failed or uncertain), Families not emailed and reminders held
behind an earlier email (below) are not work to do, so a send whose remaining
emails were cancelled, or which finished, is not in progress. The
panel shows the in-progress send that fell due most recently; with none, it
summarises the send whose occurrences fell due most recently, or, when a
stop would settle nothing of that one, an earlier send with emails that failed
before they were sent (``read_send``, #3917).

Each Family counts once, by its newest occurrence of the send (a
deliverability recovery replaces an invitation or reminder that ended unsent
with a new occurrence of the same revision). An occurrence's email is the
outbox message it points to; before preparation there is none yet, and the
email still counts as
remaining, except for a reminder whose Family's invitation failed or is
uncertain, or never reached the Family because an Administrator stopped it
(#531), or is due but not delivered to the Family yet (#2563): planning
holds that reminder until the invitation is resolved, coalesces it into the
invitation, or holds it until the invitation's schedule is edited, so it
waits in a bucket of its own instead of keeping the send in progress. So
does a reminder that planning holds until a person settles another reminder
of the Family, which failed before it was sent or is uncertain (#3920). A
preparation that failed for good also leaves its occurrence pending with no
email; its failed preparation task (``_PREPARATION_FAILED``) makes it count
as failed instead (#482). So does an email whose own delivery task failed
before it was sent (``stuck_mail``, #3734).

The scheduler plans Families a few at a time, so early in a send most
Families have no occurrence yet. Those planning still owes are counted from
the Family population with the planner's own rules (``plan_family`` and
``plan_recovery``, see ``_OWED``). They are remaining, so the total is the
whole send from its first email. While the population is being refreshed,
who will be emailed is not known, and neither is the total. While planning
is held (a campaign change or restore review, or a campaign not open for
sending), the owed Families still count, and the send is marked held.

The statements read only rows and columns the web login already reads
(``runtime_grants``). They take no lock: callers run them in
``read_transaction`` (one REPEATABLE READ, READ ONLY snapshot), never in
``work_transaction``, so a page polled during the send never waits on, or
delays, the global work-order lock the send's own workers take. Each is a
bounded scan of one campaign's Family occurrences through the existing
``definition_id`` foreign-key index plus a primary-key lookup per email, or
one anti-join over the campaign's Family rows; at launch scale (about 1,100
Families) they cost a few milliseconds.
"""

import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from django.db import connection
from django.db.models import Exists, OuterRef, Subquery

from parishkit.stewardship.campaigns.family_send_stop import (
    IN_FORCE_SQL,
    INVITED_BEFORE_SQL,
    RESEND_CUTOFF_SQL,
)
from parishkit.stewardship.campaigns.restore_review import OVERTAKEN_SQL

from .closed_mail import CLOSED_SQL
from .stuck_mail import SHOWN_STATE_SQL

FAMILY_KINDS = ("initial", "reminder")
# The current rate counts emails settled within this recent window.
RATE_WINDOW = timedelta(minutes=5)
# Too short a sample makes a rate (and a finish estimate) meaningless.
MINIMUM_SAMPLE = timedelta(seconds=30)
TENTH = Decimal("0.1")
# A Family send due within this much of now, with nothing scheduled for it
# yet, is about to start: an open page keeps checking for it.
UPCOMING = timedelta(hours=1)
# Skip and cancel reasons that mean the Family could not be emailed at all,
# as opposed to no longer needing the email (it responded, a later email
# replaced this one or reached it first, or the campaign closed).
UNREACHABLE_REASONS = ("no_deliverable_recipient", "family_ineligible")
# A reminder skipped (or its prepared email cancelled) because the Family is
# in the campaign's Reminder WorkGroup (#861) has its own bucket, so the
# Administrator sees how many Families the WorkGroup kept from a reminder.

# The send whose occurrences fell due most recently: its definition, kind,
# revision and that revision's due time. ``read_send`` orders every send by
# its revision's due time, so this one is compared with the due sends on the
# same footing (planning gives each occurrence its revision's due time).
# Only occurrences already due count: a reminder planned and prepared ahead
# of its due time (BG-12) is upcoming, not a send in progress.
_LATEST_SEND = (
    "SELECT o.definition_id, d.kind, o.revision_id, r.due_at "
    "FROM stewardship_schedule_definition d "
    "JOIN stewardship_schedule_occurrence o ON o.definition_id=d.id "
    "JOIN stewardship_schedule_revision r ON r.id=o.revision_id "
    "WHERE d.campaign_id=%(campaign)s AND d.kind IN ('initial','reminder') "
    "AND o.mode=%(mode)s AND o.production_cycle=%(cycle)s "
    "AND o.due_at<=public.stewardship_campaign_now_v1() "
    "ORDER BY o.due_at DESC, o.created_at DESC, o.id DESC LIMIT 1"
)
# Every due send: each Family schedule's current revision that is due on the
# campaign clock, whether or not planning has started it. A send that is not
# the most recently due one can still be in progress: an invitation still
# sending when a reminder falls due (the reminder coalesces into it), or a
# schedule moved to an earlier time that is already due. At most one per
# Family schedule, and there are at most 100 of those (a campaign normally
# has an invitation and a few reminders).
_DUE_SENDS = (
    "SELECT d.id, d.kind, r.id, r.due_at "
    "FROM stewardship_schedule_definition d "
    "JOIN stewardship_schedule_revision r ON r.id=d.current_revision_id "
    "WHERE d.campaign_id=%(campaign)s AND d.kind IN ('initial','reminder') "
    "AND r.due_at<=public.stewardship_campaign_now_v1() "
    "ORDER BY r.due_at DESC, d.id LIMIT 100"
)
# An occurrence's email, read by primary key. The LIMIT keeps it a per-row
# index lookup: as the outbox grows (it is never purged), a plain join may be
# planned as a scan of every message ever sent instead. Its state is the one
# it reads as: ``stuck`` for a waiting email that nothing will send without a
# person (``stuck_mail``, #3734), at one index probe per waiting email.
_EMAIL = (
    "SELECT m.id, " + SHOWN_STATE_SQL.format(m="m") + " AS state, "
    "m.created_at, m.updated_at "
    "FROM stewardship_outbox_message m WHERE m.id={}.outbox_id LIMIT 1"
)
# Each Family's newest occurrence of the send.
_LATEST = (
    "SELECT DISTINCT ON (o.target) o.id, o.target, o.state, o.reason, o.outbox_id "
    "FROM stewardship_schedule_occurrence o "
    "WHERE o.definition_id=%(definition)s AND o.revision_id=%(revision)s "
    "AND o.mode=%(mode)s AND o.production_cycle=%(cycle)s "
    "ORDER BY o.target, o.recovery_generation DESC, o.created_at DESC, o.id DESC"
)
# Whether a Family's newest occurrence ``l`` had its preparation fail for
# good (#482): a LATERAL subquery whose one column, ``failed``, is true when
# the newest task run of the occurrence's current preparation ticket
# failed. Such an occurrence stays pending without an email (the occurrence
# guard admits no pending-to-failed change without a live claim, and
# recovery gives a task up without one), so its state alone does not show
# the failure. An Admin retry adds a newer run, so until that retry fails
# too the email is remaining again. The current ticket is the one planning
# would use (``enqueue_preparation``): in Production the only one (no
# rehearsal), in Testing the campaign's current rehearsal's, so a ticket
# left by a superseded rehearsal is not counted. While go-live is under way
# (the go-live gate is set and the mode is still Testing) there is no
# current rehearsal, so a failed Testing preparation shows as remaining
# until the gate clears, as planning also waits then. Only a pending or
# running occurrence without an email can count. The lookup probes the
# ticket index by the occurrence (its leading column; the rehearsal is then
# a filter on the few rows found) and, where there is a ticket, the run
# index by root and retry sequence. ``{mode}`` and ``{campaign}`` are the
# occurrence's; Dates and mail schedules counts by the same rule (#3741).
PREPARATION_FAILED_SQL = (
    "SELECT t.state='failed' AS failed FROM stewardship_family_mail_preparation p "
    "JOIN LATERAL (SELECT r.state FROM stewardship_task_run r "
    "WHERE r.root_id=p.task_id ORDER BY r.retry_sequence DESC LIMIT 1) t ON true "
    "WHERE l.outbox_id IS NULL AND l.state IN ('pending','running') "
    "AND p.occurrence_id=l.id AND p.rehearsal_epoch_id IS NOT DISTINCT FROM "
    "(SELECT CASE WHEN {mode}='testing' THEN k.rehearsal_epoch_id END "
    "FROM stewardship_campaign_credentials k "
    "WHERE k.campaign_id={campaign} AND NOT k.go_live_gate ORDER BY k.id LIMIT 1)"
)
_PREPARATION_FAILED = PREPARATION_FAILED_SQL.format(
    mode="%(mode)s", campaign="%(campaign)s"
)
# Counts one send. The message state, when there is a message, decides the
# bucket, and otherwise the occurrence state does (not yet prepared, failed
# preparation, or not emailed, by its skip or cancel reason). A preparation
# that failed for good counts as failed although its occurrence is pending,
# and so does a stuck email, which never settled, so it has no settled time
# and changes neither the rate nor when the send finished. An email that still
# waits after the campaign's close is only cancelled, so it already counts as
# the not needed one it becomes (``closed_mail``, #4426).
_COUNTS = (
    "WITH latest AS (" + _LATEST + "), closing AS (" + CLOSED_SQL + "), emails AS ("
    "SELECT CASE "
    "WHEN m.id IS NULL THEN CASE "
    "WHEN l.state IN ('skipped','coalesced') AND l.reason=ANY(%(unreachable)s) "
    "THEN 'unreachable' "
    "WHEN l.state='skipped' AND l.reason='workgroup_excluded' THEN 'workgroup' "
    "WHEN l.state='skipped' AND l.reason='send_stopped' THEN 'stopped' "
    "WHEN l.state IN ('skipped','coalesced') THEN 'not_needed' "
    "WHEN l.state='failed' THEN 'failed' "
    "WHEN l.state='delivery_unknown' THEN 'uncertain' "
    "WHEN l.state='succeeded' THEN 'sent' "
    "WHEN f.failed THEN 'failed' "
    "ELSE 'remaining' END "
    "WHEN m.state='delivered' THEN 'sent' "
    "WHEN m.state IN ('permanent_failure','stuck') THEN 'failed' "
    "WHEN m.state='delivery_unknown' THEN 'uncertain' "
    "WHEN m.state='cancelled' AND l.reason=ANY(%(unreachable)s) THEN 'unreachable' "
    "WHEN m.state='cancelled' AND l.reason='workgroup_excluded' THEN 'workgroup' "
    "WHEN m.state='cancelled' AND l.reason='send_stopped' THEN 'stopped' "
    "WHEN m.state='cancelled' THEN 'not_needed' "
    "WHEN m.state IN ('pending','retry_wait') AND (SELECT closed FROM closing) "
    "THEN 'not_needed' "
    "ELSE 'remaining' END AS bucket, "
    "m.id IS NULL AS unprepared, m.state='stuck' AS stuck, m.created_at, "
    "CASE WHEN m.state<>'stuck' THEN m.updated_at END AS updated_at "
    "FROM latest l LEFT JOIN LATERAL (" + _EMAIL.format("l") + ") m ON true "
    "LEFT JOIN LATERAL (" + _PREPARATION_FAILED + ") f ON true"
    ") SELECT "
    "count(*) FILTER (WHERE bucket='sent'), "
    "count(*) FILTER (WHERE bucket='failed'), "
    "count(*) FILTER (WHERE bucket='failed' AND unprepared), "
    "count(*) FILTER (WHERE bucket='uncertain'), "
    "count(*) FILTER (WHERE bucket='remaining'), "
    "count(*) FILTER (WHERE bucket='remaining' AND unprepared), "
    "count(*) FILTER (WHERE bucket='unreachable'), "
    "count(*) FILTER (WHERE bucket='not_needed'), "
    "count(*) FILTER (WHERE bucket='workgroup'), "
    "count(*) FILTER (WHERE bucket='stopped'), "
    "min(created_at), "
    "max(updated_at) FILTER (WHERE bucket IN ('sent','failed','uncertain')), "
    "count(*) FILTER (WHERE bucket IN ('sent','failed','uncertain') "
    "AND updated_at>=%(since)s), "
    "count(*) FILTER (WHERE stuck) "
    "FROM emails"
)
# A Family's invitation was delivered (or a restore review assumed so), as
# planning's ``initial_delivered`` reads it; ``{target}`` is the Family's
# target. Like planning, only a selected (not removed) invitation counts.
_INVITATION_DELIVERED = (
    "(EXISTS (SELECT 1 FROM stewardship_schedule_definition i "
    "JOIN stewardship_schedule_fulfillment c ON c.definition_id=i.id "
    "WHERE i.campaign_id=%(campaign)s AND i.kind='initial' "
    "AND i.current_revision_id IS NOT NULL AND c.mode=%(mode)s "
    "AND c.target={target} AND c.slot='once' AND c.disposition='delivered') "
    "OR EXISTS (SELECT 1 FROM stewardship_schedule_definition i "
    "JOIN stewardship_restore_delivery_hold h ON h.definition_id=i.id "
    "WHERE i.campaign_id=%(campaign)s AND i.kind='initial' "
    "AND i.current_revision_id IS NOT NULL AND h.mode=%(mode)s "
    "AND h.target={target} AND h.slot='once' "
    "AND h.state='assumed_delivered'))"
)
# A Family's invitation is held because an Administrator stopped it before
# it reached them (#531), as planning's ``initial_stopped`` reads it: the
# current revision of an invitation schedule is stopped in this mode and
# cycle (and, in Testing, this rehearsal), its slot is neither fulfilled
# nor restore-held for the Family, and no invitation reached the Family.
# Planning then holds the Family's reminders (initial_unfulfilled) until a
# schedule edit makes a new send. ``{target}`` is the Family's target.
_INVITATION_STOPPED = (
    "(EXISTS (SELECT 1 FROM stewardship_schedule_definition i "
    "JOIN stewardship_family_send_stop x ON x.definition_id=i.id "
    "AND x.revision_id=i.current_revision_id "
    "WHERE i.campaign_id=%(campaign)s AND i.kind='initial' "
    "AND x.mode=%(mode)s AND x.production_cycle=%(cycle)s "
    "AND " + IN_FORCE_SQL.format(x="x") + " "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_schedule_fulfillment c "
    "WHERE c.definition_id=i.id AND c.mode=%(mode)s AND c.target={target} "
    "AND c.slot='once') "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_restore_delivery_hold h "
    "WHERE h.definition_id=i.id AND h.mode=%(mode)s AND h.target={target} "
    "AND h.slot='once' AND h.state IN ('unreviewed','assumed_delivered'))) "
    "AND NOT " + _INVITATION_DELIVERED + ")"
)
# A Family's invitation is owed to it but not delivered yet (#2563): the
# current revision of an invitation schedule is due on the campaign clock
# and not stopped in this mode and cycle (and, in Testing, this
# rehearsal), its slot is neither fulfilled nor restore-held for the
# Family, and no invitation reached the Family. That is a new send of a
# stopped invitation (Send to the rest, or another change to its
# schedule), or an invitation still going out when a reminder fell due:
# planning coalesces the Family's due reminders into the invitation, so
# they are never sent to it. ``{target}`` is the Family's target.
_INVITATION_OWED = (
    "(EXISTS (SELECT 1 FROM stewardship_schedule_definition i "
    "JOIN stewardship_schedule_revision ir ON ir.id=i.current_revision_id "
    "WHERE i.campaign_id=%(campaign)s AND i.kind='initial' "
    "AND ir.due_at<=public.stewardship_campaign_now_v1() "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_family_send_stop x "
    "WHERE x.definition_id=i.id AND x.revision_id=i.current_revision_id "
    "AND x.mode=%(mode)s AND x.production_cycle=%(cycle)s "
    "AND " + IN_FORCE_SQL.format(x="x") + ") "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_schedule_fulfillment c "
    "WHERE c.definition_id=i.id AND c.mode=%(mode)s AND c.target={target} "
    "AND c.slot='once') "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_restore_delivery_hold h "
    "WHERE h.definition_id=i.id AND h.mode=%(mode)s AND h.target={target} "
    "AND h.slot='once' AND h.state IN ('unreviewed','assumed_delivered'))) "
    "AND NOT " + _INVITATION_DELIVERED + ")"
)
# The Families whose reminder of the send is not prepared yet and can still
# be: the start of ``_WAITING``, whose other parts read ``unprepared``.
_UNPREPARED = (
    "WITH latest AS (" + _LATEST + "), unprepared AS ("
    "SELECT l.target FROM latest l "
    "LEFT JOIN LATERAL (" + _PREPARATION_FAILED + ") f ON true "
    "WHERE l.outbox_id IS NULL AND l.state IN ('pending','running') "
    "AND f.failed IS NOT TRUE)"
)
# The Families among ``unprepared`` whose newest invitation failed or is
# uncertain, and whom no invitation reached. A delivery ends the wait whatever
# became of another one, as in planning (``initial_delivered``). The newest one
# alone can't tell (#4445): a recovery generation orders the attempts of one
# revision only, so an invitation made again, that failed, comes before the
# delivered one of a later revision. The delivery is asked only for the Families
# whose newest invitation failed or is uncertain.
_INVITATION_UNDELIVERED = (
    "SELECT v.target FROM ("
    "SELECT DISTINCT ON (o.target) o.target, "
    "(o.state IN ('failed','delivery_unknown') "
    "OR m.state IN ('permanent_failure','delivery_unknown')) AS undelivered "
    "FROM stewardship_schedule_definition d "
    "JOIN stewardship_schedule_occurrence o ON o.definition_id=d.id "
    "LEFT JOIN LATERAL (" + _EMAIL.format("o") + ") m ON true "
    "WHERE d.campaign_id=%(campaign)s AND d.kind='initial' "
    "AND o.mode=%(mode)s AND o.production_cycle=%(cycle)s "
    "AND o.target IN (SELECT target FROM unprepared) "
    "ORDER BY o.target, o.recovery_generation DESC, o.created_at DESC, o.id DESC"
    ") v WHERE v.undelivered "
    "AND NOT " + _INVITATION_DELIVERED.format(target="v.target")
)
# The Families among ``unprepared`` for which planning
# holds every reminder until a person settles another one (#3920): its email
# failed before it was sent (``stuck``) or is uncertain. These are the rows
# ``plan_recovery`` blocks a Family's reminders on (``delivery_unresolved``),
# as ``plan_family`` gathers them: the newest occurrence of each reminder's
# current revision, unless that revision is stopped or the reminder is
# fulfilled or restore-held for the Family. Planning also waits for a
# reminder that is still being sent, but that one settles by itself and the
# later one then goes out, so it stays remaining. Only a row that is not
# settled costs a look at its email.
_REMINDER_UNRESOLVED = (
    "SELECT b.target FROM ("
    "SELECT DISTINCT ON (o.definition_id, o.target) "
    "o.definition_id, o.target, o.state, o.outbox_id "
    "FROM stewardship_schedule_definition d "
    "JOIN stewardship_schedule_occurrence o ON o.definition_id=d.id "
    "AND o.revision_id=d.current_revision_id "
    "WHERE d.campaign_id=%(campaign)s AND d.kind='reminder' "
    "AND d.id<>%(definition)s "
    "AND o.mode=%(mode)s AND o.production_cycle=%(cycle)s "
    "AND o.target IN (SELECT target FROM unprepared) "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_family_send_stop x "
    "WHERE x.definition_id=d.id AND x.revision_id=d.current_revision_id "
    "AND x.mode=%(mode)s AND x.production_cycle=%(cycle)s "
    "AND " + IN_FORCE_SQL.format(x="x") + ") "
    "ORDER BY o.definition_id, o.target, o.recovery_generation DESC"
    ") b LEFT JOIN LATERAL (" + _EMAIL.format("b") + ") m ON true "
    "WHERE b.state IN ('pending','running','delivery_unknown') "
    "AND (b.state='delivery_unknown' OR m.state IN ('stuck','delivery_unknown')) "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_schedule_fulfillment c "
    "WHERE c.definition_id=b.definition_id AND c.mode=%(mode)s "
    "AND c.target=b.target AND c.slot='once') "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_restore_delivery_hold h "
    "WHERE h.definition_id=b.definition_id AND h.mode=%(mode)s "
    "AND h.target=b.target AND h.slot='once' "
    "AND h.state IN ('unreviewed','assumed_delivered'))"
)
# For a reminder only: how many of its not-yet-prepared emails wait behind
# an earlier email of the Family. That is another reminder that a person must
# settle (``_REMINDER_UNRESOLVED``), or the Family's invitation, because the
# newest invitation failed or is uncertain and none was delivered
# (schedule_recovery's initial_unfulfilled and delivery_unresolved), because an
# Administrator stopped the invitation before it reached the Family
# (``_INVITATION_STOPPED``), or because the invitation is owed to the Family
# but not delivered yet
# (``_INVITATION_OWED``, #2563). Planning holds the first ones until the
# invitation is resolved or its schedule edited, and coalesces the last
# into the invitation, so they would otherwise stay "remaining" (right
# after Send to the rest, the panel and Stop this send would then follow
# the passed reminder rather than the new invitation send). Only the
# unprepared reminders' Families' invitations are read. A reminder whose
# own preparation failed is already counted as failed, not remaining, so
# it is not counted here as well. The two lists of Families are each made
# once (MATERIALIZED) and looked up, never joined: the planner can't tell how
# long they are, and a join then went through every Family's row again for
# each Family (#3930).
_WAITING = (
    _UNPREPARED
    + ", undelivered AS MATERIALIZED ("
    + _INVITATION_UNDELIVERED
    + "), unresolved AS MATERIALIZED ("
    + _REMINDER_UNRESOLVED
    + ") SELECT count(*) FROM unprepared u "
    "WHERE u.target IN (SELECT target FROM undelivered) "
    "OR u.target IN (SELECT target FROM unresolved) "
    "OR " + _INVITATION_STOPPED.format(target="u.target") + " "
    "OR " + _INVITATION_OWED.format(target="u.target")
)
# What decides whether planning still owes Families this send, read on the
# campaign clock as planning reads it (``_planning_scope``):
# - planning still creates the send's emails: the send is in the current mode
#   and Production cycle, its revision is the schedule's current one and is
#   due, the campaign has not closed, a Testing send has an active
#   rehearsal (without one, Testing planning and sending are both held, so
#   nothing more is owed), and no Administrator stopped it (#531);
# - planning is held for now: a restore review, a campaign change in
#   progress (an unreleased work gate), a campaign not yet started or not in
#   a sending state, no current credentials, or a Testing draft with no
#   Family links yet (#205);
# - the population is being refreshed (Family rows changed and not yet
#   re-counted), so who is owed is not known;
# - the active rehearsal, whose Testing responses suppress a Family's email.
_SCOPE = (
    "SELECT %(mode)s=s.mode "
    "AND (%(mode)s<>'production' OR %(cycle)s=c.production_cycle) "
    "AND d.current_revision_id IS NOT NULL AND r.id=%(revision)s "
    "AND r.due_at<=public.stewardship_campaign_now_v1() "
    "AND public.stewardship_campaign_now_v1()<cc.ends_at "
    "AND (%(mode)s<>'testing' OR e.id IS NOT NULL) "
    # A stopped send (#531): planning creates none of its emails.
    "AND NOT EXISTS (SELECT 1 FROM stewardship_family_send_stop x "
    "WHERE x.definition_id=d.id AND x.revision_id=%(revision)s "
    "AND x.mode=%(mode)s AND x.production_cycle=%(cycle)s "
    "AND " + IN_FORCE_SQL.format(x="x") + "), "
    "s.restore_review_required OR k.campaign_id IS NULL "
    "OR public.stewardship_campaign_now_v1()<cc.starts_at "
    "OR (%(mode)s='testing' AND (c.state<>'draft' "
    "OR c.active_token_generation_id IS NULL)) "
    "OR (%(mode)s='production' AND c.state NOT IN ('scheduled','active','closed')) "
    "OR EXISTS (SELECT 1 FROM stewardship_campaign_work_gate g "
    "WHERE g.campaign_id=c.id AND g.state<>'released'), "
    "coalesce(k.population_dirty,false), e.id "
    "FROM stewardship_campaign c "
    "CROSS JOIN (SELECT mode, restore_review_required "
    "FROM stewardship_system_configuration LIMIT 1) s "
    "JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id "
    "JOIN stewardship_schedule_definition d "
    "ON d.id=%(definition)s AND d.campaign_id=c.id "
    "LEFT JOIN stewardship_schedule_revision r ON r.id=d.current_revision_id "
    "LEFT JOIN LATERAL (SELECT campaign_id, population_dirty, rehearsal_epoch_id "
    "FROM stewardship_campaign_credentials "
    "WHERE campaign_id=c.id AND NOT go_live_gate ORDER BY id LIMIT 1) k ON true "
    "LEFT JOIN stewardship_rehearsal_epoch e ON e.id=k.rehearsal_epoch_id "
    "AND e.campaign_id=c.id AND e.state='active' "
    "WHERE c.id=%(campaign)s"
)
# The Families planning still owes the send, by the rules of ``plan_family``
# and ``plan_recovery`` (described in the background-processing spec's
# "Family invitations and reminders"): an active, email-eligible Family with a
# deliverable address that has not responded (its effective live submission
# in Production, a submission in the active rehearsal in Testing), with no
# occurrence of the send's revision, no fulfillment of the schedule and no
# restore hold on it, and, for a reminder, whose invitation was delivered
# (before a stopped reminder's time, for its resend: ``_LATE``) and that no later
# reminder has reached (``_NOT_OVERTAKEN``).
# An undeliverable Family is skipped once planned, and an ineligible one is
# never planned, so neither is owed. Each NOT EXISTS is an anti-join on the
# Family's target, read through the definition's own index, so the cost
# grows with the campaign's Families, not with other schedules' history.
_TARGET = "'family:'||f.id::text"
_OWED = (
    "SELECT count(*) FROM stewardship_family_campaign f "
    "WHERE f.campaign_id=%(campaign)s AND f.active AND f.email_eligible "
    "AND f.email_deliverable AND {responded} "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_schedule_occurrence o "
    "WHERE o.definition_id=%(definition)s AND o.revision_id=%(revision)s "
    "AND o.mode=%(mode)s AND o.production_cycle=%(cycle)s "
    "AND o.target=" + _TARGET + ") "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_schedule_fulfillment c "
    "WHERE c.definition_id=%(definition)s AND c.mode=%(mode)s "
    "AND c.target=" + _TARGET + ") "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_restore_delivery_hold h "
    "WHERE h.definition_id=%(definition)s AND h.mode=%(mode)s "
    "AND h.target=" + _TARGET + " AND h.state IN ('unreviewed','assumed_delivered'))"
    "{reminder}"
)
# A Family in the campaign's Reminder WorkGroup (#861) is skipped once a
# reminder is planned for it, so, like an undeliverable one, it is not owed.
_NOT_WORKGROUP = " AND NOT f.family_duid=ANY(%(workgroup)s)"
_RESPONDED = {
    "production": "f.effective_submission_id IS NULL",
    "testing": "NOT EXISTS (SELECT 1 FROM stewardship_submission s "
    "WHERE s.family_id=f.id AND s.mode='test' AND s.rehearsal_epoch_id=%(epoch)s)",
}
# A reminder is sent only after the Family's invitation was delivered (or a
# restore review assumed so); otherwise planning sends the invitation
# instead, or holds the reminder behind a failed or uncertain invitation.
# Like planning, only a selected (not removed) invitation schedule counts.
_INVITED = " AND " + _INVITATION_DELIVERED.format(target=_TARGET)
# A stopped reminder's resend due at once (#2563; background-processing
# spec, "Reminders already sent") is owed only to Families whose
# invitation was delivered before the stopped reminder's time: a Family
# whose invitation came later skips it. %(revision)s is the send's
# revision, or None for a revision not made yet (Send to the rest's count,
# ``owed_afresh``), which counts as a resend due at once.
_LATE = (
    " AND NOT EXISTS (SELECT 1 FROM (SELECT "
    + RESEND_CUTOFF_SQL.format(
        definition="%(definition)s",
        revision="%(revision)s::uuid",
        mode="%(mode)s",
        cycle="%(cycle)s",
    )
    + " AS cutoff) t WHERE t.cutoff IS NOT NULL AND NOT "
    + INVITED_BEFORE_SQL.format(
        campaign="%(campaign)s", mode="%(mode)s", target=_TARGET, cutoff="t.cutoff"
    )
    + ")"
)
# A reminder is no longer owed to a Family that a later reminder reached, or may
# have (#4145): planning makes nothing of it for that Family, so it would count as
# remaining for good. %(revision)s is as in ``_LATE``.
_NOT_OVERTAKEN = (
    f" AND {_TARGET} NOT IN ("
    + OVERTAKEN_SQL.format(
        campaign="%(campaign)s",
        definition="%(definition)s",
        revision="%(revision)s::uuid",
        mode="%(mode)s",
        cycle="%(cycle)s",
    )
    + ")"
)


# Whether an Administrator stopped the send (#531), when and who, and the
# revision first stopped: the send's own, or for a stop carried across a
# change to its email (#2553, frozen file 0216) the one it was carried from
# first. A Testing stop counts only during the rehearsal it was made in.
# Last, how many Families planning had not reached when it was stopped
# (NULL when that could not be known): they have no occurrence to count.
# Send to the rest (#2546) reads its own offer apart (send_rest_offer).
_STOP = (
    "SELECT x.created_at, x.actor_id, "
    "coalesce((x.impact->>'stopped_revision')::uuid, x.revision_id), "
    "(x.impact->>'unreached')::int "
    "FROM stewardship_family_send_stop x "
    "WHERE x.definition_id=%(definition)s AND x.revision_id=%(revision)s "
    "AND x.mode=%(mode)s AND x.production_cycle=%(cycle)s "
    "AND " + IN_FORCE_SQL.format(x="x")
)
# How many delivered emails of the send's schedule are still tried at an address
# that refused them for now (``address_retry``) and that a stop of the send would
# end (#4139). Such a stop names the schedule's current revision, and ends the
# tries of an earlier one's emails too (``family_send_stop.follow_up_stopped``);
# those that an earlier stop already ends don't count. A follow-up is opened in
# the transaction that recorded the acceptance. Second, whether each of them only
# waits to be cancelled, because the campaign has closed (``closed_mail``, #4439).
_RETRYING = (
    "SELECT count(*), coalesce(bool_and(a.state='waiting') "
    "AND (" + CLOSED_SQL + "), false) "
    "FROM stewardship_schedule_definition d "
    "JOIN stewardship_schedule_occurrence o ON o.definition_id=d.id "
    "JOIN stewardship_outbox_address_retry a ON a.message_id=o.outbox_id "
    "WHERE d.id=%(definition)s AND d.current_revision_id=%(revision)s "
    "AND o.mode=%(mode)s AND o.production_cycle=%(cycle)s "
    "AND a.state IN ('waiting','submitting') "
    "AND NOT EXISTS (SELECT 1 FROM stewardship_family_send_stop x "
    "WHERE x.definition_id=d.id AND x.mode=o.mode "
    "AND x.production_cycle=o.production_cycle "
    "AND (x.revision_id=o.revision_id OR x.created_at>a.created_at) "
    "AND " + IN_FORCE_SQL.format(x="x") + ")"
)
# What decides the Families a new revision of a schedule would be owed now
# (Send to the rest, #2546): whether the campaign's end has passed on the
# campaign clock (planning then emails nobody, #2563), whether the
# population is being refreshed (so the count is not known yet) and the
# campaign's active rehearsal, whose Testing responses suppress a Family's
# email. The same reads as ``_SCOPE``.
_AFRESH_SCOPE = (
    "SELECT public.stewardship_campaign_now_v1()>=cc.ends_at, "
    "coalesce(k.population_dirty,false), e.id "
    "FROM stewardship_campaign c "
    "JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id "
    "LEFT JOIN LATERAL (SELECT population_dirty, rehearsal_epoch_id "
    "FROM stewardship_campaign_credentials "
    "WHERE campaign_id=c.id AND NOT go_live_gate ORDER BY id LIMIT 1) k ON true "
    "LEFT JOIN stewardship_rehearsal_epoch e ON e.id=k.rehearsal_epoch_id "
    "AND e.campaign_id=c.id AND e.state='active' "
    "WHERE c.id=%(campaign)s"
)


def owed_statement(mode, kind):
    """The ``_OWED`` count for one mode and send kind."""
    return _OWED.format(
        responded=_RESPONDED[mode],
        reminder=(
            _INVITED + _LATE + _NOT_OVERTAKEN + _NOT_WORKGROUP
            if kind == "reminder"
            else ""
        ),
    )


@dataclass(frozen=True)
class SendCounts:
    """What one read of a send observed, per Family; ``progress`` derives the rest.

    ``prepare_failed`` is the part of ``failed`` that failed before an email
    existed (so Sent mail cannot show it). ``waiting`` counts reminders
    held until the Family's failed or uncertain invitation is resolved, or
    another reminder of the Family that failed before it was sent or is
    uncertain (#3920), or until a schedule edit replaces an invitation
    stopped before it reached the Family, and those whose Family's
    invitation is due but not delivered to it yet (planning coalesces them
    into it, #2563);
    ``unreachable`` Families could not be emailed (no deliverable address, or
    no longer eligible); ``not_needed`` emails were dropped because the
    Family responded, a later email replaced them or the campaign closed.
    ``recent`` counts emails settled (sent, failed or uncertain) since
    ``since``. ``started_at`` is when the send's first email was prepared,
    and ``last_settled_at`` when its most recent email settled.

    ``remaining`` includes ``unplanned``, the Families planning still owes
    the send; ``unprepared`` is the part of ``remaining`` with no email
    prepared yet (those Families included). ``unplanned`` is None when it
    cannot be known (see the module docstring): ``remaining`` then counts
    only the planned Families, and the send's total is unknown. ``held``
    is whether planning is held for now. ``workgroup`` counts reminders
    skipped because the Family is in the campaign's Reminder WorkGroup.

    ``definition_id`` and ``revision_id`` name the send, which ``mode`` and
    ``cycle`` complete. ``stopped`` counts emails not sent because an
    Administrator stopped the send (#531), and ``stopped_at`` and
    ``stopped_by`` say when and who, or are None while it is not stopped.
    ``stopped_revision`` is the revision first stopped: ``revision_id``
    itself, or, for a stop carried across a change to the send's email
    (#2553), the revision the stop was first made on (None while not
    stopped). ``stop_unreached`` is how many Families planning had not
    reached when the send was stopped, which ``stopped`` cannot count: None
    when that was not known then, and 0 while the send is not stopped.

    ``stuck`` is the part of ``failed`` whose email waits to be sent but
    that nothing will send without a person (``stuck_mail``, #3734). Such an
    email exists, so Sent mail lists it among the failed ones.

    ``retrying`` is how many emails, sent and counted so, are still tried at an
    address that refused them for now, which a stop would end (#4139). It is 0
    unless ``revision_id`` is the schedule's current one, which a stop must
    name. ``stop_revision_id`` is that one where the send shown is an earlier
    one (``read_send``), else None. ``retries_ended`` says that none of them is
    tried again, because the campaign has closed (#4439): only the panel's words
    read it, never whether the send can be stopped.
    """

    kind: str
    sent: int
    failed: int
    prepare_failed: int
    uncertain: int
    remaining: int
    waiting: int
    unreachable: int
    not_needed: int
    started_at: datetime | None
    last_settled_at: datetime | None
    recent: int
    since: datetime
    now: datetime
    unprepared: int = 0
    unplanned: int | None = 0
    held: bool = False
    workgroup: int = 0
    definition_id: UUID | None = None
    revision_id: UUID | None = None
    mode: str = ""
    cycle: int = 0
    stopped: int = 0
    stopped_at: datetime | None = None
    stopped_by: UUID | None = None
    stopped_revision: UUID | None = None
    stop_unreached: int | None = 0
    stuck: int = 0
    retrying: int = 0
    stop_revision_id: UUID | None = None
    retries_ended: bool = False

    @property
    def outbox_failed(self):
        """Failed emails that exist, so Sent mail can show them."""
        return self.failed - self.prepare_failed

    @property
    def unsent(self):
        """Failed emails that failed before they were sent (#3917)."""
        return self.prepare_failed + self.stuck

    @property
    def in_progress(self):
        """Whether the send still has work to do (see the module docstring)."""
        return self.remaining > 0 or self.unplanned is None

    @property
    def not_sent(self):
        """Families the send did not email: unreachable, no longer needed,
        in the Reminder WorkGroup or skipped by a stop."""
        return self.unreachable + self.not_needed + self.workgroup + self.stopped

    @property
    def unsettled(self):
        """Whether a stop would still find an email of the send to settle.

        Work left to do, an email stuck before it was sent (#3734), or one
        whose preparation failed for good, so that it was never made
        (#3917). No work goes on for the last two, but a stop cancels the
        email or skips its occurrence, and Send to the rest then emails the
        Family.
        """
        return self.in_progress or self.unsent > 0

    @property
    def stoppable(self):
        """Whether Stop this send applies (#531): not stopped, and either
        ``unsettled`` or with addresses still tried again (#4139)."""
        return (self.unsettled or self.retrying > 0) and self.stopped_at is None


def read_send(campaign_id, mode, cycle, now):
    """Read the send in progress, else the most recent send, else None.

    The send in progress that fell due most recently is returned. Every due
    send (each schedule's current revision, started or not) is considered as
    well as the send whose occurrences fell due most recently. So a moved
    schedule's new due time, or a new send's first minute, shows as soon as
    Families are owed, and an invitation still sending is not hidden by a
    reminder that fell due after it. With nothing in
    progress, the most recent send with occurrences is returned (its
    ``in_progress`` is False), for the panel's one-line summary, unless a
    send that fell due as recently or later was stopped before any Family
    was planned (#2546): that stopped send is returned instead, so the
    panel shows it and offers Send to the rest for it. A stop carried from
    the most recent send to the new revision a change to its email made
    (#2553) is not such a send: the most recent send, which holds what was
    sent and its own stop, is returned.

    When a stop would settle nothing of that send, one that failed may be
    hidden behind it: an invitation whose emails could not be made, once a
    reminder falls due, or a Send to the rest, which is due a minute before
    the send it replaces. So another due send that can still be stopped is
    returned in its place (#3917), if Send to the rest would still email a
    Family whose email failed (``_UNSENT_OF``); of several, the one that
    fell due most recently. Every due send was counted above, so this costs
    a query only when such a send exists.

    An email's text or time may be changed after all of it went out, while a
    second address is still tried. The send that went out is shown, and
    ``stop_revision_id`` names the schedule's new version, which a stop names
    (#4139). If only the text changed, it is still the send shown once stopped,
    with that stop. An earlier send than the one shown isn't returned for such
    tries alone: the panel shows one send, and the tries end by themselves
    within a day.

    ``cycle`` is the campaign's Production cycle in Production and 0 in
    Testing, so a campaign returned to Testing and confirmed again shows only
    its current cycle's sends. The caller owns the (read-only) transaction.
    """
    if not isinstance(campaign_id, UUID):
        raise TypeError("A send belongs to one campaign.")
    values = {
        "campaign": campaign_id,
        "mode": mode,
        "cycle": cycle,
        "since": now - RATE_WINDOW,
        "unreachable": list(UNREACHABLE_REASONS),
    }
    with connection.cursor() as cursor:
        cursor.execute(_LATEST_SEND, values)
        latest = cursor.fetchone()
        cursor.execute(_DUE_SENDS, values)
        due = cursor.fetchall()
        # The latest send is usually also a due current revision: count it once.
        sends = [
            send
            for send in due
            if latest is None or (send[0], send[2]) != (latest[0], latest[2])
        ]
        if latest is not None:
            sends.append(latest)
        # Newest due first; on a tie the send whose occurrences fell due most
        # recently goes first.
        sends.sort(key=lambda send: (send[3], send is latest), reverse=True)
        last = stopped = stopped_due = None
        current = {(send[0], send[2]) for send in due}
        unsettled = []
        for definition, kind, revision, due_at in sends:
            counts = _count(
                cursor,
                values | {"definition": definition, "revision": revision},
                kind,
                now,
            )
            if counts.in_progress:
                return counts
            if counts.stoppable and (definition, revision) in current:
                unsettled.append(counts)
            if latest is not None and (definition, revision) == (latest[0], latest[2]):
                last = counts
            elif (
                stopped is None
                and counts.stopped_at is not None
                and (latest is None or due_at >= latest[3])
                and (latest is None or counts.stopped_revision != latest[2])
            ):
                # Stopped before planning reached any Family: no occurrence
                # makes it the latest send, however recently it fell due.
                # A stop carried across a change to its email (#2553) from
                # the latest send is that send's stop: the panel keeps
                # showing the latest send, with what it sent.
                stopped, stopped_due = counts, due_at
    shown = stopped or last
    if (
        stopped is not None
        and last is not None
        and last.stopped_at is None
        and stopped.definition_id == last.definition_id
        and stopped_due == latest[3]
    ):
        # The latest send's text was corrected after it went out, and the stop
        # names the new version (#4139): keep showing what was sent.
        shown = replace(
            last,
            retrying=0,
            stopped_at=stopped.stopped_at,
            stopped_by=stopped.stopped_by,
            stopped_revision=stopped.stopped_revision,
            stop_unreached=stopped.stop_unreached,
        )
    if shown is None or (shown.unsettled and shown.stopped_at is None):
        return shown
    for counts in unsettled:
        if counts.unsettled and owed_afresh(
            campaign_id,
            counts.definition_id,
            counts.kind,
            mode,
            cycle,
            unsent_of=counts.revision_id,
        ):
            return counts
    for counts in unsettled:
        if (
            counts.retrying
            and counts.definition_id == shown.definition_id
            and counts.revision_id != shown.revision_id
        ):
            return replace(
                shown,
                retrying=counts.retrying,
                retries_ended=counts.retries_ended,
                stop_revision_id=counts.revision_id,
            )
    return shown


def count_send(campaign_id, definition_id, revision_id, kind, mode, cycle, now):
    """Count one named send, as ``read_send`` counts the one it returns.

    Stop this send (#531) reads the send its preview names with it, in
    whatever transaction its caller holds.
    """
    values = {
        "campaign": campaign_id,
        "mode": mode,
        "cycle": cycle,
        "since": now - RATE_WINDOW,
        "unreachable": list(UNREACHABLE_REASONS),
        "definition": definition_id,
        "revision": revision_id,
    }
    with connection.cursor() as cursor:
        return _count(cursor, values, kind, now)


def _count(cursor, values, kind, now):
    """Count one send: its occurrences, held reminders and owed Families."""
    cursor.execute(_COUNTS, values)
    (
        sent,
        failed,
        prepare_failed,
        uncertain,
        remaining,
        unprepared,
        unreachable,
        not_needed,
        workgroup,
        stopped,
        started_at,
        last_settled_at,
        recent,
        stuck,
    ) = cursor.fetchone()
    waiting = 0
    if kind == "reminder" and unprepared:
        cursor.execute(_WAITING, values)
        waiting = cursor.fetchone()[0]
    unplanned, held = _owed(cursor, values, kind)
    cursor.execute(_STOP, values)
    stop = cursor.fetchone() or (None, None, None, 0)
    retrying, retries_ended = 0, False
    # Testing mail is never followed up, and a stopped send can't be stopped
    # again, so nobody needs its count (Home reads this on every load).
    if values["mode"] == "production" and stop[0] is None:
        cursor.execute(_RETRYING, values)
        retrying, retries_ended = cursor.fetchone()
    return SendCounts(
        kind=kind,
        sent=sent,
        failed=failed,
        prepare_failed=prepare_failed,
        uncertain=uncertain,
        remaining=remaining - waiting + (unplanned or 0),
        waiting=waiting,
        unreachable=unreachable,
        not_needed=not_needed,
        started_at=started_at,
        last_settled_at=last_settled_at,
        recent=recent,
        since=values["since"],
        now=now,
        unprepared=unprepared - waiting + (unplanned or 0),
        unplanned=unplanned,
        held=held,
        workgroup=workgroup,
        definition_id=values["definition"],
        revision_id=values["revision"],
        mode=values["mode"],
        cycle=values["cycle"],
        stopped=stopped,
        stopped_at=stop[0],
        stopped_by=stop[1],
        stopped_revision=stop[2],
        stop_unreached=stop[3],
        stuck=stuck,
        retrying=retrying,
        retries_ended=retries_ended,
    )


def _owed(cursor, values, kind):
    """(Families planning still owes the send or None if unknowable, held).

    Zero when planning creates no more of the send's emails (see
    ``_SCOPE``), so an old revision, a closed campaign, a schedule not yet
    due and a Testing send without an active rehearsal all owe nothing.
    None while the population is being refreshed.
    """
    cursor.execute(_SCOPE, values)
    row = cursor.fetchone()
    if row is None or not row[0]:
        return 0, False
    _, held, dirty, epoch = row
    if dirty:
        return None, held
    return _owed_count(cursor, values, kind, epoch), held


def _owed_count(cursor, values, kind, epoch, also=""):
    """Run the ``_OWED`` count for ``values`` and the rehearsal ``epoch``.

    ``also`` is one more SQL condition on the Family row ``f`` (with its
    own parameters in ``values``), for a part of the count.
    """
    extra = {"epoch": epoch}
    if kind == "reminder":
        from parishkit.stewardship.campaigns.models import Campaign
        from parishkit.stewardship.source.workgroups import excluded_duids

        settings = (
            Campaign.objects.filter(pk=values["campaign"])
            .values_list("active_configuration__values", flat=True)
            .first()
        )
        extra["workgroup"] = sorted(excluded_duids(settings or {}))
    cursor.execute(owed_statement(values["mode"], kind) + also, values | extra)
    return cursor.fetchone()[0]


# Of the Families a new revision is owed, those whose email of the
# revision %(failed_of)s failed (its occurrence failed, or its email failed
# for good): Send to the rest's preview names them apart (#2546).
_FAILED_OF = (
    " AND EXISTS (SELECT 1 FROM stewardship_schedule_occurrence o "
    "LEFT JOIN LATERAL (" + _EMAIL.format("o") + ") m ON true "
    "WHERE o.definition_id=%(definition)s AND o.revision_id=%(failed_of)s "
    "AND o.mode=%(mode)s AND o.production_cycle=%(cycle)s "
    "AND o.target=" + _TARGET + " "
    "AND (o.state='failed' OR m.state='permanent_failure'))"
)
# Of the Families a new revision is owed, those whose email of the revision
# %(unsent_of)s failed before it was sent: it could not be prepared
# (``PREPARATION_FAILED_SQL``), or its delivery task failed (``stuck_mail``).
# A Family that has answered, or can't be emailed any more, is owed nothing,
# so its failed email does not keep an old send on the panel (#3917).
_UNSENT_OF = (
    " AND EXISTS (SELECT 1 FROM stewardship_schedule_occurrence l "
    "LEFT JOIN LATERAL (" + _EMAIL.format("l") + ") m ON true "
    "LEFT JOIN LATERAL (" + _PREPARATION_FAILED + ") p ON true "
    "WHERE l.definition_id=%(definition)s AND l.revision_id=%(unsent_of)s "
    "AND l.mode=%(mode)s AND l.production_cycle=%(cycle)s "
    "AND l.target=" + _TARGET + " AND (p.failed OR m.state='stuck'))"
)


def owed_afresh(
    campaign_id, definition_id, kind, mode, cycle, failed_of=None, unsent_of=None
):
    """The Families a new revision of one schedule would be owed now (#2546).

    Send to the rest's count: the panel's own count of Families not reached
    yet (``_OWED``, by planning's rules), for a revision that has no
    occurrence yet, so every Family whose slot of the schedule is not
    fulfilled (or restore-held) and that planning would email counts. None
    while the Family population is being refreshed, when it cannot be known;
    0 once the campaign's end has passed on the campaign clock, even before
    it is closed, since planning then emails nobody (#2563). For a reminder
    whose stopped send it resends, only Families whose invitation was
    delivered before the stopped reminder's time count (``_LATE``), and for
    any reminder only those that no later one reached (``_NOT_OVERTAKEN``). With
    ``failed_of`` (a revision), only those whose email of that revision
    failed are counted; with ``unsent_of``, only those whose email of that
    revision failed before it was sent.
    """
    values = {
        "campaign": campaign_id,
        "definition": definition_id,
        # No occurrence has a null revision, so none is excluded by it.
        "revision": None,
        "mode": mode,
        "cycle": cycle,
        "failed_of": failed_of,
        "unsent_of": unsent_of,
    }
    with connection.cursor() as cursor:
        cursor.execute(_AFRESH_SCOPE, values)
        row = cursor.fetchone()
        if row is None:
            return 0
        ended, dirty, epoch = row
        if ended:
            return 0
        if dirty:
            return None
        also = "" if failed_of is None else _FAILED_OF
        if unsent_of is not None:
            also += _UNSENT_OF
        return _owed_count(cursor, values, kind, epoch, also)


# Go-live's mail preparation, while it is unfinished (``mail_preparation``).
PREPARING = "preparing"
PREPARATION_FAILED = "failed"


def unfinished_preparation(campaign_id):
    """The campaign's go-live mail preparation that isn't done yet, if any.

    The one rule for "unfinished", failed or not: ``mail_preparation`` says
    which, and Home asks for it inside its own statement (``next_mail``).
    """
    from parishkit.stewardship.campaigns.runtime_models import (
        ActivationCatchUpDemand,
    )

    return ActivationCatchUpDemand.objects.filter(
        campaign_id=campaign_id, completed_at__isnull=True
    )


def mail_preparation(campaign_id, mode):
    """The state of go-live's unfinished mail preparation, or None (#3724).

    Go-live after the campaign's start prepares all mail already due (the
    activation catch-up), and every invitation, reminder and report email is
    held until that is done. ``PREPARATION_FAILED`` once the newest run of its
    task has failed, so nothing more happens until an Administrator retries
    it; ``PREPARING`` otherwise, including between automatic retries and
    after that Retry, which adds a newer run. None once it has completed, for
    a campaign that never had one, and in Testing. One query in Production,
    and none in Testing.
    """
    from .models import TaskRun

    if mode != "production":
        return None
    newest = TaskRun.objects.filter(root_id=OuterRef("task_root_id")).order_by(
        "-retry_sequence"
    )
    states = list(
        unfinished_preparation(campaign_id).values_list(
            Subquery(newest.values("state")[:1]), flat=True
        )
    )
    if not states:
        return None
    return PREPARATION_FAILED if "failed" in states else PREPARING


def upcoming(campaign, mode, cycle, now):
    """Whether a Production Family send is about to start (or just started).

    True while an invitation or reminder is due within an hour either side
    of now and nothing due has been scheduled for it yet. An open page then
    keeps checking, so it switches to the send by itself. Testing sends are
    not followed this way. A reminder prepared ahead (BG-12) has occurrences
    before its due time; those do not count, so it shows as upcoming until
    it is due. While go-live's catch-up, which schedules the invitations, is
    unfinished, ``mail_preparation`` decides instead
    (``send_reads.read_progress``).
    """
    from parishkit.stewardship.campaigns.schedule_models import (
        ScheduleDefinition,
        ScheduleOccurrence,
    )

    if mode != "production" or campaign.state in {"closed", "archived"}:
        return False
    scheduled = ScheduleOccurrence.objects.filter(
        definition_id=OuterRef("pk"),
        mode=mode,
        production_cycle=cycle,
        due_at__lte=now,
    )
    return (
        ScheduleDefinition.objects.filter(
            campaign_id=campaign.pk,
            kind__in=FAMILY_KINDS,
            removed_at__isnull=True,
            current_revision__due_at__gt=now - UPCOMING,
            current_revision__due_at__lte=now + UPCOMING,
        )
        .exclude(Exists(scheduled))
        .exists()
    )


@dataclass(frozen=True)
class SendProgress:
    """A send's counts with its progress, rate and timing, ready to show.

    ``total`` is the emails this send is sending: sent, failed, uncertain
    and remaining. Reminders held behind an earlier email, Families that
    could not be emailed and emails no longer needed are shown beside it,
    not in it, so the send can finish. ``done`` counts those settled (sent,
    failed or uncertain). ``rate`` is emails settled per minute, to one
    decimal place: over the recent window while the send runs, over the
    whole send once it has finished, and None until there is enough to
    measure. ``finish_at`` and ``minutes_left`` estimate when the remaining
    emails will have settled at that rate; there is no estimate while
    delivery is paused or while nothing is settling. ``stalled`` is a
    running send with nothing settled in the recent window.

    ``total`` counts the Families planning has not reached yet, so it is the
    whole send from its first email. When they cannot be counted
    (``SendCounts.unplanned`` is None), ``total`` and ``percent`` are None,
    rather than a share of the emails planned so far, and there is no finish
    estimate; the send stays active while its total is unknown.
    """

    counts: SendCounts
    total: int | None
    done: int
    percent: int | None
    active: bool
    paused: bool
    stalled: bool
    rate: Decimal | None
    finish_at: datetime | None
    minutes_left: int | None
    finished_at: datetime | None


def _per_minute(count, elapsed):
    """``count`` per minute over ``elapsed``, or None for too short a sample."""
    if elapsed < MINIMUM_SAMPLE:
        return None
    return (Decimal(count) * 60 / Decimal(elapsed.total_seconds())).quantize(
        TENTH, ROUND_HALF_UP
    )


def progress(counts, *, paused=False):
    """Derive progress, rate and finish estimate from one read.

    ``paused`` is whether the campaign's mail is paused now, in Testing or
    Production (the campaign's pause control, not whether messages have
    been held yet: a worker holds each message only when it reaches it).
    Pure, so the arithmetic (empty, running, stalled, paused and finished
    sends) is unit tested without a database. The percentage rounds down,
    so a send shows 100% only when nothing remains.
    """
    done = counts.sent + counts.failed + counts.uncertain
    known = counts.unplanned is not None
    total = done + counts.remaining if known else None
    active = counts.in_progress
    percent = None if not known else 100 if total == 0 else done * 100 // total
    rate = finish_at = minutes_left = finished_at = None
    if active:
        # A send younger than the window is measured from its own start.
        start = max(counts.since, counts.started_at or counts.now)
        rate = _per_minute(counts.recent, counts.now - start)
        # Without the total there is nothing to estimate the finish from.
        if rate and known and not paused:
            minutes_left = math.ceil(counts.remaining / rate)
            finish_at = counts.now + timedelta(minutes=minutes_left)
    elif counts.last_settled_at is not None:
        finished_at = counts.last_settled_at
        if counts.started_at is not None:
            rate = _per_minute(done, finished_at - counts.started_at)
    return SendProgress(
        counts=counts,
        total=total,
        done=done,
        percent=percent,
        active=active,
        paused=active and paused,
        stalled=active and rate is not None and rate == 0,
        rate=rate,
        finish_at=finish_at,
        minutes_left=minutes_left,
        finished_at=finished_at,
    )
