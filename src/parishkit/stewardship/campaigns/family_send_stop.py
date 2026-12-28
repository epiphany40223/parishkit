"""Which Family sends an Administrator stopped (#531).

A send is one revision of one invitation or reminder schedule in one mode
and Production cycle (0 in Testing); a ``FamilySendStop`` row stops it.
Family planning creates and selects nothing for a stopped send, and
dispatch admission cancels its unsent email, both with the reason
``send_stopped``. The stop itself, its preview and its effect are in
``accounts/family_send_stop_commands.py`` and frozen file 0208; see the
background-processing spec, "Stopping a Family send".

A Testing stop is in force only while the rehearsal it was made in is the
campaign's current one (``rehearsal_epoch``; None while there is none). A
go-live clears the campaign's rehearsal and its cleanup deletes the
rehearsal's Testing occurrences, so a rehearsal started after a go-live is
cancelled or withdrawn sends the schedule again, as it would have without
the stop. A Production stop is always in force: its send is already one
Production cycle's.
"""

from django.db.models import F, Q

from .credential_models import CampaignCredentialState
from .delivery_control_models import FamilySendStop
from .runtime_models import ActivationCatchUpDemand
from .schedule_models import ScheduleSelection

# The reason a stopped send's occurrences are skipped and its unsent email
# is cancelled with.
SEND_STOPPED = "send_stopped"
# The same rule for SQL readers: whether the stop row aliased ``{x}`` is in
# force, as ``current_epoch`` and the predicate
# ``stewardship_family_send_stopped_v1`` (frozen file 0208) read it.
IN_FORCE_SQL = (
    "{x}.rehearsal_epoch_id IS NOT DISTINCT FROM (CASE WHEN {x}.mode='testing' "
    "THEN (SELECT k.rehearsal_epoch_id FROM stewardship_campaign_credentials k "
    "WHERE k.campaign_id={x}.campaign_id ORDER BY k.id LIMIT 1) END)"
)


# A stopped reminder's resend (#2563; background-processing spec,
# "Reminders already sent"): when the reminder schedule ``{definition}``'s
# revision ``{revision}`` is a resend due at once (its due time not after
# the moment it was made: a Send to the rest, or an edit into the past)
# and a stop in force names an earlier revision of it, the reminder's own
# time; else NULL. The resend is then owed only to Families whose
# invitation was delivered before that time. The reminder's own time is
# the due time of its latest selected revision that was set ahead (due
# after the moment it was made), so a chain of resends keeps the original
# time, and a reminder re-dated later and stopped again has the new one;
# when none was set ahead, the earliest stopped revision's. It is never
# later than the resend's own due time. Only selected revisions count: an
# applied configuration gives an unchanged schedule a revision row too,
# which is never selected. ``{revision}`` may be NULL: a revision not made
# yet, which Send to the rest's count reads as a resend due now, every
# stop in force then counting (``owed_afresh``). ``{mode}`` and
# ``{cycle}`` are the send's.
RESEND_CUTOFF_SQL = (
    "(SELECT least(coalesce("
    "(SELECT ar.due_at FROM stewardship_schedule_selection a "
    "JOIN stewardship_schedule_revision ar ON ar.id=a.selected_revision_id "
    "WHERE a.definition_id={definition} AND ar.due_at>ar.created_at "
    "ORDER BY a.version DESC LIMIT 1), min(sr.due_at)), "
    "coalesce((SELECT dr.due_at FROM stewardship_schedule_revision dr "
    "WHERE dr.id={revision}), "
    "date_trunc('minute',public.stewardship_campaign_now_v1()))) "
    "FROM stewardship_family_send_stop x "
    "JOIN stewardship_schedule_revision sr ON sr.id=x.revision_id "
    "WHERE x.definition_id={definition} "
    "AND x.revision_id IS DISTINCT FROM {revision} "
    "AND x.mode={mode} AND x.production_cycle={cycle} "
    "AND " + IN_FORCE_SQL.format(x="x") + " "
    "AND ({revision} IS NULL OR EXISTS (SELECT 1 "
    "FROM stewardship_schedule_revision cr "
    "WHERE cr.id={revision} AND cr.due_at<=cr.created_at)) "
    # No such stop: no row, so NULL.
    "HAVING count(*)>0)"
)
# Whether the Family ``{target}``'s invitation was delivered (or a restore
# review assumed so) before ``{cutoff}``, as planning reads it
# (``_invited_before``): its delivered fulfillment was recorded before
# then (for an email not sure it arrived, when an Administrator resolved it
# as delivered). Like planning, only a selected (not removed) invitation
# counts.
INVITED_BEFORE_SQL = (
    "(EXISTS (SELECT 1 FROM stewardship_schedule_definition i "
    "JOIN stewardship_schedule_fulfillment c ON c.definition_id=i.id "
    "WHERE i.campaign_id={campaign} AND i.kind='initial' "
    "AND i.current_revision_id IS NOT NULL AND c.mode={mode} "
    "AND c.target={target} AND c.slot='once' AND c.disposition='delivered' "
    "AND c.created_at<{cutoff}) "
    "OR EXISTS (SELECT 1 FROM stewardship_schedule_definition i "
    "JOIN stewardship_restore_delivery_hold h ON h.definition_id=i.id "
    "WHERE i.campaign_id={campaign} AND i.kind='initial' "
    "AND i.current_revision_id IS NOT NULL AND h.mode={mode} "
    "AND h.target={target} AND h.slot='once' "
    "AND h.state='assumed_delivered'))"
)


def current_epoch(campaign_id, mode):
    """The rehearsal a stop made now in ``mode`` names, and is in force for.

    The campaign's current rehearsal in Testing (None while there is none,
    including while a go-live runs), and always None in Production.
    """
    if mode != "testing":
        return None
    return (
        CampaignCredentialState.objects.filter(campaign_id=campaign_id)
        .order_by("pk")
        .values_list("rehearsal_epoch_id", flat=True)
        .first()
    )


def stop_waits(campaign_id, mode):
    """Whether a stop must wait for go-live's unfinished catch-up (#3722).

    Go-live after the campaign's start plans every message due by then, one
    Family at a time. Its checkpoint guard (``stewardship_checkpoint_guard_v1``)
    requires an occurrence of each due invitation and reminder for each
    Family and knows nothing of stops, while planning creates none for a
    stopped send. So a stop made meanwhile would keep the catch-up from ever
    finishing, and all campaign mail held with it.

    A caller that records a stop holds the work-order lock: go-live creates
    the catch-up, and its last checkpoint finishes it, only under that lock.
    A stop never stands before its own cycle's catch-up starts: it names the
    current Production cycle, a campaign is activated at most once in a cycle,
    and only that activation, after the start, creates a catch-up.
    """
    return (
        mode == "production"
        and ActivationCatchUpDemand.objects.filter(
            campaign_id=campaign_id, completed_at__isnull=True
        ).exists()
    )


def _in_force(campaign_id, mode, cycle):
    """The stops in force for ``campaign_id``'s sends in ``mode`` and ``cycle``."""
    return FamilySendStop.objects.filter(
        campaign_id=campaign_id,
        mode=mode,
        production_cycle=cycle,
        rehearsal_epoch_id=current_epoch(campaign_id, mode),
    )


def stopped_definitions(definitions, mode, cycle):
    """The ids of ``definitions`` whose current revision is stopped.

    ``definitions`` are one campaign's ScheduleDefinition rows; ``mode``
    and ``cycle`` are the planning scope's (``cycle`` is 0 in Testing).
    """
    current = {row.pk: row.current_revision_id for row in definitions}
    if not current:
        return set()
    return {
        definition
        for definition, revision in _in_force(definitions[0].campaign_id, mode, cycle)
        .filter(definition_id__in=current)
        .values_list("definition_id", "revision_id")
        if current.get(definition) == revision
    }


def resend_cutoffs(definitions, mode, cycle):
    """Each stopped reminder's resend due at once in ``definitions``, and
    the time a Family's invitation must have been delivered before for the
    resend to be owed to it (#2563; ``RESEND_CUTOFF_SQL``).

    ``definitions`` are one campaign's ScheduleDefinition rows with their
    current revisions; ``mode`` and ``cycle`` are the planning scope's.
    Returns ``{definition_id: cutoff}`` for every reminder whose current
    revision is a resend due at once (its due time not after the moment it
    was made) while a stop in force names an earlier revision of it. The
    cutoff is the reminder's own time: the due time of its latest selected
    revision set ahead (due after the moment it was made), or, when none
    was, the earliest such stopped revision's; never later than the
    resend's own. A reminder re-dated to a later time is owed by the normal
    rules, so it is absent.
    """
    resends = {
        row.pk: row.current_revision
        for row in definitions
        if row.kind == "reminder"
        and row.current_revision is not None
        and row.current_revision.due_at <= row.current_revision.created_at
    }
    if not resends:
        return {}
    earliest = {}
    for definition, revision, due_at in (
        _in_force(definitions[0].campaign_id, mode, cycle)
        .filter(definition_id__in=resends)
        .values_list("definition_id", "revision_id", "revision__due_at")
    ):
        if revision != resends[definition].pk and (
            definition not in earliest or due_at < earliest[definition]
        ):
            earliest[definition] = due_at
    return {
        definition: min(_set_ahead(definition) or stopped, resends[definition].due_at)
        for definition, stopped in earliest.items()
    }


def _set_ahead(definition_id):
    """The due time of the schedule's latest selected revision set ahead
    (due after the moment it was made), or None when none was."""
    return (
        ScheduleSelection.objects.filter(
            definition_id=definition_id,
            selected_revision__due_at__gt=F("selected_revision__created_at"),
        )
        .order_by("-version")
        .values_list("selected_revision__due_at", flat=True)
        .first()
    )


def occurrence_stopped(occurrence, mode):
    """Whether ``occurrence`` belongs to a stopped send in ``mode``."""
    return (
        _in_force(occurrence.definition.campaign_id, mode, occurrence.production_cycle)
        .filter(
            definition_id=occurrence.definition_id,
            revision_id=occurrence.revision_id,
        )
        .exists()
    )


def follow_up_stopped(occurrence, mode, accepted_at):
    """Whether a stop ends the later tries of an email accepted at ``accepted_at``.

    Either a stop of ``occurrence``'s own send, or one of the same schedule
    made after the email was accepted (#4136): the schedule's text or time was
    changed in between, so that stop names a later revision. A stop from
    before the acceptance does not count: the email is then the one that Send
    to the rest sent. A stop carried to a changed email keeps its first time
    (frozen file 0216), so it does not count for that email either.
    """
    return (
        _in_force(occurrence.definition.campaign_id, mode, occurrence.production_cycle)
        .filter(definition_id=occurrence.definition_id)
        .filter(Q(revision_id=occurrence.revision_id) | Q(created_at__gt=accepted_at))
        .exists()
    )


# Whether the outbox message whose id is the SQL expression ``{message}``
# is a Family email (an invitation or reminder) of a stopped send. Sent mail
# offers no resend of one and refuses it (#531; ``message_send_stopped``);
# its bulk Send again leaves it out. Rows the web login reads.
MESSAGE_STOPPED_SQL = (
    "EXISTS (SELECT 1 FROM stewardship_outbox_message sm "
    "JOIN stewardship_schedule_occurrence so ON so.id=sm.semantic_key "
    "JOIN stewardship_family_send_stop x ON x.definition_id=so.definition_id "
    "AND x.revision_id=so.revision_id AND x.mode=so.mode "
    "AND x.production_cycle=so.production_cycle AND "
    + IN_FORCE_SQL.format(x="x")
    + " WHERE sm.id={message} AND sm.purpose IN ('initial','reminder'))"
)


# Whether the outbox message whose id is the SQL expression ``{message}``
# is a reminder email that planning cancelled because the Family's
# invitation reached it after a stopped reminder's time (#2563): its
# occurrence was skipped as ``invitation_after_reminder``. The Family skips
# that reminder, so Sent mail offers no resend of it and refuses one, as
# for a stopped send's email; its bulk Send again leaves it out. Rows the
# web login reads.
MESSAGE_LATE_SQL = (
    "EXISTS (SELECT 1 FROM stewardship_outbox_message lm "
    "JOIN stewardship_schedule_occurrence lo ON lo.id=lm.semantic_key "
    "WHERE lm.id={message} AND lm.purpose='reminder' AND lo.state='skipped' "
    "AND lo.reason='invitation_after_reminder')"
)


def message_send_stopped(message_id):
    """Whether a Family email (invitation or reminder) belongs to a stopped send.

    Sent mail refuses to send such an email again (#531): the stop covers
    the whole send, so dispatch would only cancel it. False for any other
    email.
    """
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT " + MESSAGE_STOPPED_SQL.format(message="%s"), [message_id]
        )
        return cursor.fetchone()[0]


def message_invitation_after_reminder(message_id):
    """Whether a reminder email was cancelled because the Family's
    invitation reached it after a stopped reminder's time (#2563;
    ``MESSAGE_LATE_SQL``). Sent mail refuses to send it again."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT " + MESSAGE_LATE_SQL.format(message="%s"), [message_id])
        return cursor.fetchone()[0]
