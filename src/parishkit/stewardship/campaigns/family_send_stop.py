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

from .credential_models import CampaignCredentialState
from .delivery_control_models import FamilySendStop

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
