"""Start, list, settle and release a restore review (#537).

A restore puts the database back to a backup's moment. Emails that went out
after the backup are not recorded in it, so the site must not simply carry on:
the ordinary planner would send them again. The review is the pause between:

1. ``begin_review`` (the operator's ``restore-begin`` command, after the
   restore and before web starts) closes the site: Family access, Family mail
   and ordinary background work stop (the existing restore gate). It also
   ends every restored sign-in (#3727).
2. ``list_held_emails`` holds every Production invitation and reminder that was
   due at the restore and may have gone out after the backup
   (``stewardship_restore_hold_candidates_v1``). A hold only suppresses.
3. ``settle_held_email`` records an Administrator's decision on one hold:
   assume it was sent, or send it again.
4. ``release_review`` reopens the site. Its SQL refuses while any email still
   needs a hold, so every hold can be decided during the review; one left
   undecided stays in force until an Administrator decides it after release
   (``settle_held_email`` again, #757).

The Restore review page (``accounts/restore_review_views.py``) reads
``review_state`` and decides a whole send at once with ``settle_group``. After
release, the Held emails page reads ``held_emails`` (the same groups, for every
restore's undecided holds of the current campaign) and decides a send with
``settle_group(..., after_release=True)`` (#757).

Every rule lives in the SQL guards (migration 0017, and migration 0048 for
the after-release decisions of #757); these functions only order the locks,
supply exact inputs and, for a reminder a later one superseded, give a plain
reason before the guard would refuse. No Family code or link is created,
replaced or cancelled anywhere here: the backup's codes and links keep working.
Release and every decision need a signed-in Administrator, however old the
sign-in (#1547); the session and sign-in are recorded with the decision.
"""

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.db.models import F, Q

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.observability import correlation
from parishkit.stewardship.storage import StaleRecordError

from .credential_models import FamilyCampaign
from .models import (
    Campaign,
    RestoreDeliveryHold,
    RestoreHoldResolution,
    RuntimeTransition,
    ScheduleDefinition,
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from .runtime_models import CampaignWorkGate
from .work_locks import lock_current_campaign_exports, lock_work_order

# The two decisions on a held email. Each is final (the SQL guard enforces
# it): an assumption may already have cancelled the unsent copy, so a later
# "send again" would send nothing. There is no "not needed": it would release
# the email like "send again" without saying so.
DECISIONS = frozenset({"assumed_delivered", "resend_authorized"})

# Outbox states of a later reminder that reached its Family or may have:
# being submitted, delivery unknown, or delivered (as in migration 0048).
REACHED = ("submitting", "delivery_unknown", "delivered")


@contextmanager
def _review_transaction(correlation_id):
    """One durable transaction in the lifecycle lock order.

    The global work order comes first, then the current campaign's export
    lock, since starting or ending a review changes export admission (#147).
    """
    if not isinstance(correlation_id, UUID):
        raise TypeError("A restore review step needs a correlation id.")
    with correlation(correlation_id), transaction.atomic(durable=True):
        lock_work_order()
        lock_current_campaign_exports()
        yield SystemConfiguration.objects.get()


def _instant(authenticated_at):
    """The sign-in instant a decision records, read now if it is a callable.

    A pk-admin session's instant must be read in the transaction that records
    the decision (``sessions.sign_in_instant`` locks the session and writes
    its notice there), so the pages pass a callable. The caller calls this
    only once nothing but the write is left, so a refused or repeated step
    reports no privileged action (#3754).
    """
    return authenticated_at() if callable(authenticated_at) else authenticated_at


def _uuid(*values):
    """Refuse anything but UUIDs, so a caller cannot pass a name or a string."""
    if not all(isinstance(value, UUID) for value in values):
        raise TypeError("Restore review identities must be UUIDs.")


class ReviewStart(NamedTuple):
    """What ``begin_review`` did: the review in force and whether it is new.

    ``transition`` is the new ``restore_begin`` row, or None when a review of
    the same backup was already open and nothing was written.
    """

    restore_id: UUID
    backup_at: datetime
    started: bool
    transition: RuntimeTransition | None


def begin_review(*, backup_at, reason, correlation_id):
    """Close the site for review after a restore; returns a ``ReviewStart``.

    ``backup_at`` is when the restored backup was taken (its set's name). The
    guard admits only the admin-recovery login and the schema owner, a backup
    time not in the future, and a new restore id, so a second restore starts
    a new review. Mode, campaign and every Family credential stay as restored.

    The same transaction ends every sign-in the backup holds (#3727): the
    Admin sessions here, and each Family session and pending Google sign-in
    by the new transition itself (``accounts.sessions.last_restore_at``).

    Re-running it while a review of the same backup is open (a recovery
    restart, say) writes nothing, ends no session made since, and reports
    that review (#799): a new transition would replace its restore id and move
    its held-email cutoff. The SQL guard refuses that insert too, so a caller
    that skipped this check still fails closed.
    """
    if not isinstance(backup_at, datetime) or backup_at.tzinfo is None:
        raise TypeError("The backup time must be timezone-aware.")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024:
        raise ValueError("A restore review needs a short reason.")
    from parishkit.stewardship.accounts.sessions import end_restored_admin_sessions

    with _review_transaction(correlation_id) as runtime:
        # The work-order lock is held, so no other transition can open or
        # release a review between this read and the insert below.
        if runtime.restore_review_required and runtime.restore_backup_at == backup_at:
            return ReviewStart(
                runtime.restore_id, runtime.restore_backup_at, False, None
            )
        transition = RuntimeTransition.objects.create(
            request_id=uuid4(),
            expected_version=runtime.version,
            action="restore_begin",
            before_mode=runtime.mode,
            after_mode=runtime.mode,
            before_campaign_id=runtime.current_campaign_id,
            after_campaign_id=runtime.current_campaign_id,
            restore_id=uuid4(),
            backup_at=backup_at,
            reason=reason.strip(),
            actor_id=None,
            correlation_id=correlation_id,
        )
        end_restored_admin_sessions(correlation_id=correlation_id)
        return ReviewStart(transition.restore_id, backup_at, True, transition)


def list_held_emails(*, actor_id, correlation_id):
    """Hold every due Production Family email with no recorded outcome.

    Safe to repeat: a slot this restore already holds is left alone. Returns
    the number of new holds. Refused outside a restore review.
    """
    _uuid(actor_id)
    with _review_transaction(correlation_id), connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_restore_hold_inventory_v1(%s,%s)",
            [actor_id, correlation_id],
        )
        return cursor.fetchone()[0]


def holds_needed():
    """How many emails still need a hold before the site can be released."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM public.stewardship_restore_hold_candidates_v1()"
        )
        return cursor.fetchone()[0]


def settle_held_email(
    *,
    hold_id,
    expected_version,
    state,
    evidence,
    actor_id,
    session_id,
    authenticated_at,
    correlation_id,
):
    """Record one Administrator decision on a held email; returns the record.

    ``assumed_delivered`` keeps it from ever being sent; ``resend_authorized``
    lets the ordinary planner send the restored link (once the site is
    released, or at once after release). A hold is decided once, during the
    review or after release (#757), and only for the current campaign; a
    decided hold never changes. A resend is refused while another restore's
    hold still keeps the same email back, and, for a reminder, once a later
    reminder for the same Family was delivered, is on its way or its delivery
    is unknown (``ValueError`` here; the SQL guard refuses it too, and the
    Family dispatch check never sends such a resend after a later reminder):
    it would arrive out of order, so it can only be assumed sent. A repeat
    of the same decision returns the first record; a different one on a
    changed hold is stale.
    """
    _uuid(hold_id, actor_id, session_id)
    if state not in DECISIONS:
        raise ValueError("Unknown held-email decision.")
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 1024:
        raise ValueError("A held-email decision needs a short note.")
    if type(expected_version) is not int or expected_version < 1:
        raise ValueError("The hold version must be a positive integer.")
    with _review_transaction(correlation_id):
        # Lock only the hold: web may read the schedule definition but not
        # lock it.
        hold = (
            RestoreDeliveryHold.objects.select_for_update(of=("self",))
            .select_related("definition__current_revision")
            .get(pk=hold_id)
        )
        existing = RestoreHoldResolution.objects.filter(
            hold=hold, version=expected_version + 1
        ).first()
        if existing:
            if (existing.actor_id, existing.state, existing.evidence) != (
                actor_id,
                state,
                evidence,
            ):
                raise StaleRecordError("This held email changed; reload it.")
            return existing
        if hold.version != expected_version:
            raise StaleRecordError("This held email changed; reload it.")
        if state == "resend_authorized" and _superseded(hold):
            raise ValueError(
                "A later reminder reached this Family or is on its way; "
                "assume this one sent."
            )
        return RestoreHoldResolution.objects.create(
            hold=hold,
            version=expected_version + 1,
            state=state,
            evidence=evidence,
            actor_id=actor_id,
            session_id=session_id,
            authenticated_at=authenticated_at,
            correlation_id=correlation_id,
        )


def release_review(
    *,
    request_id,
    expected_runtime_version,
    actor_id,
    session_id,
    authenticated_at,
    correlation_id,
):
    """Reopen the site after review; returns the transition.

    The SQL refuses while any email still needs a hold (``holds_needed``;
    find them first), then clears the restore gate. A repeat of the same
    request returns the first transition. Mode and campaign stay as
    restored. ``authenticated_at`` is the instant or a callable
    (``_instant``).
    """
    _uuid(request_id, actor_id, session_id)
    if type(expected_runtime_version) is not int or expected_runtime_version < 1:
        raise ValueError("Runtime version must be a positive integer.")
    with _review_transaction(correlation_id) as runtime:
        existing = RuntimeTransition.objects.filter(request_id=request_id).first()
        if existing:
            if (existing.action, existing.actor_id) != ("restore_release", actor_id):
                raise StaleRecordError("This release request was used differently.")
            return existing
        if runtime.version != expected_runtime_version:
            raise StaleRecordError("The site changed; reload before releasing.")
        authenticated_at = _instant(authenticated_at)
        return RuntimeTransition.objects.create(
            request_id=request_id,
            expected_version=runtime.version,
            action="restore_release",
            before_mode=runtime.mode,
            after_mode=runtime.mode,
            before_campaign_id=runtime.current_campaign_id,
            after_campaign_id=runtime.current_campaign_id,
            restore_id=runtime.restore_id,
            backup_at=runtime.restore_backup_at,
            reason="",
            actor_id=actor_id,
            session_id=session_id,
            authenticated_at=authenticated_at,
            correlation_id=correlation_id,
        )


class ReleaseRefused(Exception):
    """The site cannot be released yet; ``reason`` says why.

    ``needs_holds``: an email still needs a hold (find them again first);
    ``blocked``: a purge or campaign change is still running.
    """

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def release_refusal(runtime=None):
    """Why the release guard would refuse now, or "" (mirrors migration 0046).

    The guard refuses everything with one SQLSTATE (23514), so the page asks
    this first and names the reasons a person can act on. ``release_review``
    itself leaves every refusal to the guard.
    """
    runtime = runtime or SystemConfiguration.objects.get()
    if holds_needed():
        return "needs_holds"
    purging = Campaign.objects.filter(
        pk=runtime.current_campaign_id,
        state__in=("purging", "purge_cleanup_failed"),
    ).exists()
    if (
        purging
        or CampaignWorkGate.objects.filter(state__in=("preparing", "running")).exists()
    ):
        return "blocked"
    return ""


def _later_reached(definition, mode, due_at):
    """Later reminders of ``definition``'s campaign that reached a Family or may have.

    A later reminder counts once it was delivered, is being submitted or its
    delivery is unknown, even if it was removed since; ``definition``, the
    earlier reminder's, never counts itself (migration 0048).
    """
    later = ScheduleOccurrence.objects.filter(
        definition__campaign_id=definition.campaign_id,
        definition__kind="reminder",
        mode=mode,
        due_at__gt=due_at,
    ).exclude(definition_id=definition.pk)
    return later.filter(
        Q(outbox_id__in=OutboxMessage.objects.filter(state__in=REACHED).values("id"))
        | Q(
            pk__in=ScheduleFulfillment.objects.filter(disposition="delivered").values(
                "occurrence_id"
            )
        )
    )


def later_reminder_reached(definition, mode, target, due_at):
    """Whether a reminder due after ``due_at`` reached this Family or may have.

    After release the planner goes on sending later reminders while an
    earlier one stays held. Sending the earlier one again then would arrive
    out of order (#757). A later reminder of the same campaign counts once it
    was delivered, is being submitted or its delivery is unknown, even if it
    was removed since. ``definition`` is the earlier reminder's, which never
    counts itself. This mirrors the SQL in migration 0048: the decision guard
    and the Family dispatch check enforce the rule for every login; the
    callers here only give a plain reason first. Like them it compares due
    times, not the reminders' own times as ``OVERTAKEN_SQL`` does (#4145).
    """
    return _later_reached(definition, mode, due_at).filter(target=target).exists()


# A reminder's own time as of its revision ``{revision}`` (#4145): the due time of
# the latest revision selected by then that was set ahead (due after the moment it
# was made) or, when none was, of the earliest one, and never later than that of
# ``{revision}`` itself. So a changed text, a time changed to one already past and
# Send to the rest keep the time it had, while one moved to a time still ahead
# counts from there. ``{revision}`` may be NULL: a revision not made yet, due now
# (``send_progress.owed_afresh``). #2563 reads the same time of a stopped one
# (``family_send_stop.RESEND_CUTOFF_SQL``).
_SELECTED_BY_THEN = (
    "FROM stewardship_schedule_selection a "
    "JOIN stewardship_schedule_revision ar ON ar.id=a.selected_revision_id "
    "WHERE a.definition_id={definition} AND a.version<=coalesce("
    "(SELECT max(av.version) FROM stewardship_schedule_selection av "
    "WHERE av.definition_id={definition} AND av.selected_revision_id={revision}), "
    "a.version)"
)
_OWN_TIME_SQL = (
    "least(coalesce("
    "(SELECT ar.due_at " + _SELECTED_BY_THEN + " AND ar.due_at>ar.created_at "
    "ORDER BY a.version DESC LIMIT 1), "
    "(SELECT min(ar.due_at) " + _SELECTED_BY_THEN + ")), "
    "coalesce((SELECT dr.due_at FROM stewardship_schedule_revision dr "
    "WHERE dr.id={revision}), "
    "date_trunc('minute',public.stewardship_campaign_now_v1())))"
)
# The targets of the Families that a later reminder reached or may have, so that the
# reminder ``{definition}`` is no longer owed to them (#4143, #4145): another
# reminder of the campaign, even one removed since, whose own time is later, in the
# same mode and Production cycle, that was delivered, is being submitted or has an
# unknown delivery. Own time is compared with own time, so an earlier reminder sent
# to the rest after the later one's time overtakes nothing. A later one that a
# restore review only assumes sent does not count. The paused-delivery resume plan
# (frozen file 0294) applies the same test. Counting many Families, look their
# targets up in this list (IN), never join it: the planner can't tell how long it
# is, and may go through all of it for each Family. OFFSET 0 keeps the times
# compared once for each revision, not for each email.
OVERTAKEN_SQL = (
    "SELECT lo.target FROM (SELECT ls.selected_revision_id AS revision_id "
    "FROM stewardship_schedule_definition ld "
    "JOIN stewardship_schedule_selection ls ON ls.definition_id=ld.id "
    "WHERE ld.campaign_id={campaign} AND ld.kind='reminder' "
    "AND ld.id<>{definition} AND "
    + _OWN_TIME_SQL.format(definition="ld.id", revision="ls.selected_revision_id")
    + ">"
    + _OWN_TIME_SQL
    + " OFFSET 0) later "
    "JOIN stewardship_schedule_occurrence lo ON lo.revision_id=later.revision_id "
    "WHERE lo.mode={mode} AND lo.production_cycle={cycle} "
    "AND (EXISTS (SELECT 1 FROM stewardship_outbox_message lm "
    "WHERE lm.id=lo.outbox_id AND lm.state IN ("
    + ",".join(f"'{state}'" for state in REACHED)
    + ")) OR EXISTS (SELECT 1 FROM stewardship_schedule_fulfillment lf "
    "WHERE lf.occurrence_id=lo.id AND lf.disposition='delivered'))"
)
# Whether the outbox message whose id is the SQL expression ``{message}`` is a
# reminder email that a later reminder overtook: Sent mail then doesn't send it
# again (#4143), as planning doesn't. Rows the web login reads.
MESSAGE_OVERTAKEN_SQL = (
    "EXISTS (SELECT 1 FROM stewardship_schedule_occurrence eo "
    "JOIN stewardship_schedule_definition ed ON ed.id=eo.definition_id "
    "WHERE eo.outbox_id={message} AND ed.kind='reminder' AND EXISTS ("
    + OVERTAKEN_SQL.format(
        campaign="ed.campaign_id",
        definition="ed.id",
        revision="eo.revision_id",
        mode="eo.mode",
        cycle="eo.production_cycle",
    )
    + " AND lo.target=eo.target))"
)


def message_overtaken(message_id):
    """Whether a reminder email was overtaken by a later reminder
    (``MESSAGE_OVERTAKEN_SQL``). False for any other email."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT " + MESSAGE_OVERTAKEN_SQL.format(message="%s"), [message_id]
        )
        return cursor.fetchone()[0]


def reminder_times(definitions, mode, target, cycle):
    """Each reminder schedule in ``definitions`` by id: its own time, and whether
    a later reminder overtook it for the Family ``target`` (``OVERTAKEN_SQL``).

    One query. ``mode`` and ``cycle`` are the planning scope's (``cycle`` is 0
    in Testing).
    """
    if not definitions:
        return {}
    names = dict(definition="d.id", revision="d.current_revision_id")
    rule = OVERTAKEN_SQL.format(
        campaign="d.campaign_id", mode="%(mode)s", cycle="%(cycle)s", **names
    )
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT d.id, {_OWN_TIME_SQL.format(**names)}, "
            f"EXISTS ({rule} AND lo.target=%(target)s) "
            "FROM stewardship_schedule_definition d WHERE d.id=ANY(%(ids)s)",
            {
                "ids": [row.pk for row in definitions],
                "mode": mode,
                "target": target,
                "cycle": cycle,
            },
        )
        return {key: (own, late) for key, own, late in cursor.fetchall()}


def overtaken_reminders(definitions, mode, target, cycle):
    """The ids of the reminder schedules in ``definitions`` that a later reminder
    overtook for the Family ``target`` (``reminder_times``)."""
    times = reminder_times(definitions, mode, target, cycle)
    return {key for key, (_own, late) in times.items() if late}


def _superseded(hold):
    """Whether "send again" on this held email would arrive out of order.

    The held reminder's due time is its current revision's, as the planner
    reads it; an invitation is never superseded.
    """
    definition = hold.definition
    # A removed schedule has no current revision; the planner sends nothing
    # for it, so there is nothing to put out of order.
    if definition.kind != "reminder" or definition.current_revision is None:
        return False
    return later_reminder_reached(
        definition, hold.mode, hold.target, definition.current_revision.due_at
    )


# ------------------------------------------------- the Restore review page

# Group actions on the Restore review page: which holds each one settles.
# Both settle only what nobody has decided yet: every decision is final.
GROUP_ACTIONS = {
    "assume": ("assumed_delivered", frozenset({"unreviewed"})),
    "resend": ("resend_authorized", frozenset({"unreviewed"})),
}


class ResendBlocked(ValueError):
    """ "Send these again" is refused for a send; ``reason`` names why.

    The decision guard (migrations 0017 and 0048) refuses these too, but with
    one SQLSTATE and by rolling the whole send back; the page names them.
    """

    reason = ""


class SupersededResend(ResendBlocked):
    """A resend that would arrive after a later reminder (#757).

    A later reminder for one of the send's Families was delivered, is on its
    way or has an unknown delivery, so the send can only be assumed sent.
    """

    reason = "superseded"


class HeldByAnotherRestore(ResendBlocked):
    """Another restore's hold still keeps one of these emails back.

    That hold is undecided or assumed sent, so a resend here would send
    nothing; the guard refuses it.
    """

    reason = "held_elsewhere"


RESEND_BLOCKS = {
    error.reason: error for error in (SupersededResend, HeldByAnotherRestore)
}


def resend_block(definition, keys):
    """Why "Send these again" is refused for these holds of one send, or "".

    ``definition`` is the send's schedule (with its current revision) and
    ``keys`` the undecided holds' ``(mode, target, slot)``. Mirrors the two
    resend rules of the decision guard (migration 0048).

    A restore holds an email at most once (``restore_hold_semantic``), so a
    second undecided or assumed-sent hold on one of these emails is another
    restore's. During a review ``keys`` are that restore's; after release
    they may span restores, and two undecided holds on one email then block
    each other's resend just as the guard does: they can only be assumed sent.
    """
    keys = set(keys)
    if not keys:
        return ""
    holding = Counter(
        RestoreDeliveryHold.objects.filter(
            definition_id=definition.pk, state__in=("unreviewed", "assumed_delivered")
        ).values_list("mode", "target", "slot")
    )
    if any(holding[key] > 1 for key in keys):
        return HeldByAnotherRestore.reason
    # A removed schedule has no current revision: nothing to put out of order.
    if definition.kind == "reminder" and definition.current_revision is not None:
        due_at = definition.current_revision.due_at
        for mode in {mode for mode, _, _ in keys}:
            targets = {target for key_mode, target, _ in keys if key_mode == mode}
            if (
                _later_reached(definition, mode, due_at)
                .filter(target__in=targets)
                .exists()
            ):
                return SupersededResend.reason
    return ""


@dataclass(frozen=True)
class HeldGroup:
    """One send's held emails: the invitation or one reminder, by state.

    The counts are emails (distinct mode, Family and slot), not holds: after
    release two restores can hold one email (#757), and the page counts it
    once. ``held_count`` is the number of undecided holds, which a decision
    settles and the exact-count check compares.
    """

    definition_id: UUID
    kind: str
    # None once the schedule was removed (it has no current revision).
    due_at: datetime | None
    unreviewed: int = 0
    assumed: int = 0
    resend: int = 0
    # Undecided emails of Families that can be emailed now (active,
    # email-eligible, deliverable, no response). The rest are inert: held
    # because eligibility may have changed since the backup, but nothing would
    # be sent to them. A decision still covers every undecided hold.
    reachable: int = 0
    # Why "Send these again" is refused for this send (a ResendBlocked
    # reason), or "" when it is not.
    resend_blocked: str = ""
    # Undecided holds; None means one per undecided email.
    held_count: int | None = None

    @property
    def inert(self):
        """Undecided emails of Families that cannot be emailed now."""
        return self.unreviewed - self.reachable

    @property
    def settles(self):
        """How many undecided holds a decision on this send settles."""
        return self.unreviewed if self.held_count is None else self.held_count

    @property
    def reason_id(self):
        """The id of the row's line saying why a choice is unavailable."""
        return f"restore-reason-{self.definition_id}"

    def count(self, action):
        """How many holds ``action`` (a GROUP_ACTIONS key) would settle."""
        return self.settles if action in GROUP_ACTIONS else 0


@dataclass(frozen=True)
class ReviewState:
    """What the Restore review page shows; never a Family code or link."""

    restore_id: UUID
    runtime_version: int
    backup_at: datetime
    restored_at: datetime
    mode: str
    campaign_name: str | None
    campaign_state: str | None
    listed: bool
    groups: tuple
    # Emails being handed to the provider at the backup: never held; the
    # delivery warning settles them after release.
    in_flight: int = 0
    paused: bool = False
    # Emails that still need a hold: release is refused until this is 0.
    needed: int = 0
    # Emailable Families whose undecided invitation keeps their reminders back.
    reminders_blocked: int = 0

    @property
    def to_decide(self):
        """Whether an email needs a hold, or has one, to decide on (#3961).

        Finding the emails turns needed into listed and deciding keeps them
        listed, so the answer is the same through every step of a review.
        """
        return bool(self.needed or self.listed)

    @property
    def decides(self):
        """Whether the page offers to find held emails (#3961).

        Not in Testing, and not without a current campaign, unless an email
        still needs a hold or has one.
        """
        return self.mode == "production" and bool(self.campaign_name or self.to_decide)

    @property
    def unsettled(self):
        """Undecided emails of Families that can be emailed now; they stay held."""
        return sum(group.reachable for group in self.groups)

    @property
    def inert(self):
        """Undecided holds that would send nothing now (counted apart)."""
        return sum(group.unreviewed for group in self.groups) - self.unsettled

    @property
    def release_outcome(self):
        """What Families get once the site is released, as one word for the page."""
        if self.mode != "production":
            return "testing"
        if self.campaign_state == "active":
            return "paused" if self.paused else "open"
        if self.campaign_state == "scheduled":
            return "scheduled"
        return "closed"


def review_state():
    """The current restore review, or None when the site is not under review."""
    runtime = SystemConfiguration.objects.get()
    if not runtime.restore_review_required:
        return None
    campaign = (
        Campaign.objects.select_related("active_configuration")
        .filter(pk=runtime.current_campaign_id)
        .first()
    )
    groups, reminders_blocked = _groups(
        runtime, RestoreDeliveryHold.objects.filter(restore_id=runtime.restore_id)
    )
    return ReviewState(
        restore_id=runtime.restore_id,
        runtime_version=runtime.version,
        backup_at=runtime.restore_backup_at,
        restored_at=runtime.restore_activated_at,
        mode=runtime.mode,
        campaign_name=campaign.active_configuration.name if campaign else None,
        campaign_state=campaign.state if campaign else None,
        listed=bool(groups),
        groups=groups,
        in_flight=_in_flight(runtime),
        paused=bool(campaign and campaign.delivery_paused),
        needed=holds_needed(),
        reminders_blocked=reminders_blocked,
    )


@dataclass(frozen=True)
class HeldEmails:
    """What the Held emails page shows after release (#757); never a code or link.

    ``groups`` are the current campaign's sends with any restore's hold, by
    send, with the same counts as the Restore review page; ``undecided`` is
    how many emails nobody has decided yet. ``restore_id`` is the latest
    restore's, which a decision's preview carries: holds are added only
    during a review, so a new restore since the preview changes it.
    """

    groups: tuple
    reminders_blocked: int = 0
    restore_id: UUID | None = None

    @property
    def undecided(self):
        """Emails nobody has decided yet, whether or not they would send now."""
        return sum(group.unreviewed for group in self.groups)


def held_emails():
    """Every restore's holds of the current campaign, or None during a review.

    After release a hold left undecided keeps its email back (and an
    undecided invitation its Family's reminders) until an Administrator
    decides it; only the current campaign's holds can be decided, because
    the planner never acts on another campaign's (migration 0048). During a
    review the Restore review page decides them instead.
    """
    runtime = SystemConfiguration.objects.get()
    if runtime.restore_review_required:
        return None
    if runtime.current_campaign_id is None:
        return HeldEmails(groups=())
    groups, reminders_blocked = _groups(
        runtime,
        RestoreDeliveryHold.objects.filter(
            definition__campaign_id=runtime.current_campaign_id
        ),
    )
    return HeldEmails(
        groups=groups,
        reminders_blocked=reminders_blocked,
        restore_id=runtime.restore_id,
    )


def undecided_emails(campaign_id):
    """How many of the campaign's held emails nobody has decided (Home's notice).

    Emails, not holds: two restores can hold one email.
    """
    return (
        RestoreDeliveryHold.objects.filter(
            definition__campaign_id=campaign_id, state="unreviewed"
        )
        .values_list("definition_id", "mode", "target", "slot")
        .distinct()
        .count()
    )


def _groups(runtime, holds):
    """The held-email groups of ``holds`` by send, and the blocked-reminder count.

    ``holds`` is one restore's holds (the Restore review page) or every
    restore's holds of the current campaign (the Held emails page). Returns
    ``(groups, reminders_blocked)``: a tuple of ``HeldGroup`` sorted by due
    time, and how many emailable Families an undecided invitation (of any
    restore) keeps from getting reminders.
    """
    fields = {
        "unreviewed": "unreviewed",
        "assumed_delivered": "assumed",
        "resend_authorized": "resend",
    }
    reachable = {
        f"family:{identifier}"
        for identifier in FamilyCampaign.objects.filter(
            campaign_id=runtime.current_campaign_id,
            active=True,
            email_eligible=True,
            email_deliverable=True,
            effective_submission_id__isnull=True,
        ).values_list("pk", flat=True)
    }
    # Each send's emails by state (a set, so an email two restores hold
    # counts once), its undecided hold count, and its undecided emails.
    emails, held, undecided_keys = {}, {}, set()
    for definition_id, kind, due_at, state, mode, target, slot in holds.values_list(
        "definition_id",
        "definition__kind",
        "definition__current_revision__due_at",
        "state",
        "mode",
        "target",
        "slot",
    ):
        if state not in fields:
            continue
        by_state = emails.setdefault((definition_id, kind, due_at), {})
        by_state.setdefault(fields[state], set()).add((mode, target, slot))
        if state == "unreviewed":
            held[definition_id] = held.get(definition_id, 0) + 1
            undecided_keys.add((definition_id, kind, mode, target, slot))
    undecided = [(d, kind, target) for d, kind, _, target, _ in undecided_keys]
    # A reminder waits for its Family's undecided invitation, and "send
    # again" on an email whose latest attempt ended (failed, or skipped as
    # undeliverable) sends nothing until deliverability changes: neither
    # would be sent now, so neither is counted as an email to decide.
    own_invitations = {target for _, kind, target in undecided if kind == "initial"}
    # Any restore's undecided invitation keeps the Family's reminders back.
    invitation_waits = own_invitations | set(
        RestoreDeliveryHold.objects.filter(
            definition__campaign_id=runtime.current_campaign_id,
            definition__kind="initial",
            mode="production",
            state="unreviewed",
        ).values_list("target", flat=True)
    )
    ended = _ended_emails(
        runtime, {target for _, _, target in undecided if target in reachable}
    )
    reachable_counts = {}
    for definition_id, kind, target in undecided:
        if target not in reachable or (
            (kind == "reminder" and target in invitation_waits)
            or (definition_id, target) in ended
        ):
            continue
        reachable_counts[definition_id] = reachable_counts.get(definition_id, 0) + 1
    # Each send's undecided emails, for the resend rules.
    keys = {}
    for definition_id, _, mode, target, slot in undecided_keys:
        keys.setdefault(definition_id, []).append((mode, target, slot))
    definitions = ScheduleDefinition.objects.select_related("current_revision").in_bulk(
        list(keys)
    )
    blocked = {
        definition_id: resend_block(definition, keys[definition_id])
        for definition_id, definition in definitions.items()
    }
    groups = tuple(
        HeldGroup(
            definition_id,
            kind,
            due_at,
            reachable=reachable_counts.get(definition_id, 0),
            resend_blocked=blocked.get(definition_id, ""),
            held_count=held.get(definition_id, 0),
            **{field: len(members) for field, members in by_state.items()},
        )
        # By due time, the invitation before a reminder due at the same time;
        # a removed schedule (no due time) last.
        for (definition_id, kind, due_at), by_state in sorted(
            emails.items(),
            key=lambda item: (
                item[0][2] is None,
                item[0][2] or datetime.min,
                item[0][1] != "initial",
            ),
        )
    )
    return groups, len(invitation_waits & reachable)


def _ended_emails(runtime, targets):
    """The ``(definition, target)`` pairs whose email ended without sending and
    that planning would not make again now, for Families emailable now.

    Read for the current revision and Production cycle, as the hold
    candidates are (migrations 0017 and 0289). An email that failed, or was
    skipped since its Family could not be emailed, is made again only after
    the Family's return (``recovery_event``), and a reminder only by
    ``reminder_can_return``'s rules: not once a later one replaces it.
    """
    if not targets:
        return set()
    # The planner imports the campaign models too; here, not at the top.
    from .deliverability_recovery import (
        UNREACHABLE,
        recovery_event,
        reminder_can_return,
    )
    from .family_schedule_planning import PREPARE_AHEAD, _invited_before
    from .runtime import _now

    campaign = Campaign.objects.get(pk=runtime.current_campaign_id)
    definitions = list(
        ScheduleDefinition.objects.select_related("current_revision").filter(
            campaign_id=campaign.pk,
            current_revision__isnull=False,
            kind__in=("initial", "reminder"),
        )
    )
    soon = _now() + PREPARE_AHEAD
    latest = {}
    rows = (
        ScheduleOccurrence.objects.select_related("definition")
        .filter(
            definition__campaign_id=campaign.pk,
            definition__kind__in=("initial", "reminder"),
            revision_id=F("definition__current_revision_id"),
            production_cycle=campaign.production_cycle,
            mode="production",
            slot="once",
            target__in=targets,
        )
        .order_by("target", "-recovery_generation", "-created_at")
    )
    for row in rows:
        latest.setdefault((row.definition_id, row.target), row)

    def made_again(row):
        """Whether planning would make ``row``'s email again now."""
        if recovery_event(row, UUID(row.target.removeprefix("family:"))) is None:
            return False
        return row.definition.kind == "initial" or reminder_can_return(
            row,
            definitions,
            soon=soon,
            invited_before=lambda due: _invited_before(
                definitions, row.mode, row.target, due
            ),
        )

    return {
        key
        for key, row in latest.items()
        if (
            row.state == "failed"
            or (row.state == "skipped" and row.reason in UNREACHABLE)
        )
        and not made_again(row)
    }


def _in_flight(runtime):
    """Invitations and reminders the restored data shows mid-hand-off."""
    if runtime.mode != "production" or runtime.current_campaign_id is None:
        return 0
    return OutboxMessage.objects.filter(
        campaign_id=runtime.current_campaign_id,
        mode="production",
        purpose__in=("initial", "reminder"),
        state__in=("submitting", "delivery_unknown"),
    ).count()


def settle_group(
    *,
    definition_id,
    action,
    expected_count,
    evidence,
    actor_id,
    session_id,
    authenticated_at,
    correlation_id,
    after_release=False,
    expected_restore_id=None,
):
    """Settle one send's held emails at once; returns how many emails it settled.

    ``action`` is a GROUP_ACTIONS key. ``expected_count`` is the count the
    Administrator confirmed in the preview: if the holds changed since (more
    were listed, or another Administrator decided some), nothing is settled.
    Each hold gets its own audited decision, all in one transaction.

    During a review it settles that restore's holds of the send. With
    ``after_release`` (the Held emails page, #757) it settles every
    restore's undecided holds of the send, which must be the current
    campaign's; a review begun since the preview settles nothing, because
    its own page decides its holds. ``expected_restore_id`` is the latest
    restore when the preview was read: holds are added only during a review,
    so a restore since then (even one that added as many holds as were
    decided meanwhile, keeping the count) settles nothing either.
    ``authenticated_at`` is the instant or a callable (``_instant``).
    """
    _uuid(definition_id, actor_id, session_id)
    if action not in GROUP_ACTIONS:
        raise ValueError("Unknown held-email action.")
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 1024:
        raise ValueError("A held-email decision needs a short note.")
    if type(expected_count) is not int or expected_count < 1:
        raise ValueError("Nothing to settle.")
    state, from_states = GROUP_ACTIONS[action]
    with _review_transaction(correlation_id) as runtime:
        if runtime.restore_review_required == after_release:
            # The page the preview came from no longer applies: the site was
            # released, or a new review began.
            raise StaleRecordError("The restore review changed; review again.")
        if after_release and runtime.restore_id != expected_restore_id:
            raise StaleRecordError("Another restore happened; review again.")
        scope = (
            {"definition__campaign_id": runtime.current_campaign_id}
            if after_release
            else {"restore_id": runtime.restore_id}
        )
        # Lock only the holds: web may read the schedule definition but not
        # lock it (as in settle_held_email).
        holds = list(
            RestoreDeliveryHold.objects.select_for_update(of=("self",))
            .select_related("definition__current_revision")
            .filter(definition_id=definition_id, state__in=from_states, **scope)
            .order_by("pk")
        )
        if len(holds) != expected_count:
            raise StaleRecordError("These held emails changed; review them again.")
        # A resend the decision guard would refuse (another restore's hold
        # keeps an email back, or a later reminder overtook it: migrations
        # 0017 and 0048) would roll back the whole send with one SQLSTATE;
        # name the reason instead, before anything is written.
        if action == "resend" and (
            reason := resend_block(
                holds[0].definition,
                [(hold.mode, hold.target, hold.slot) for hold in holds],
            )
        ):
            raise RESEND_BLOCKS[reason](reason)
        authenticated_at = _instant(authenticated_at)
        for hold in holds:
            RestoreHoldResolution.objects.create(
                hold=hold,
                version=hold.version + 1,
                state=state,
                evidence=evidence.strip(),
                actor_id=actor_id,
                session_id=session_id,
                authenticated_at=authenticated_at,
                correlation_id=correlation_id,
            )
        return len({(hold.mode, hold.target, hold.slot) for hold in holds})
