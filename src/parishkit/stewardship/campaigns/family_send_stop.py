"""Which Family sends an Administrator stopped (#531).

A send is one revision of one invitation or reminder schedule in one mode
and Production cycle (0 in Testing); a ``FamilySendStop`` row stops it.
Family planning creates and selects nothing for a stopped send, and
dispatch admission cancels its unsent email, both with the reason
``send_stopped``. The stop itself, its preview and its effect are in
``accounts/family_send_stop_commands.py`` and frozen file 0208; see the
background-processing spec, "Stopping a Family send".
"""

from .delivery_control_models import FamilySendStop

# The reason a stopped send's occurrences are skipped and its unsent email
# is cancelled with.
SEND_STOPPED = "send_stopped"


def stopped_definitions(definitions, mode, cycle):
    """The ids of ``definitions`` whose current revision is stopped.

    ``definitions`` are ScheduleDefinition rows; ``mode`` and ``cycle`` are
    the planning scope's (``cycle`` is 0 in Testing).
    """
    current = {row.pk: row.current_revision_id for row in definitions}
    return {
        definition
        for definition, revision in FamilySendStop.objects.filter(
            definition_id__in=current,
            mode=mode,
            production_cycle=cycle,
        ).values_list("definition_id", "revision_id")
        if current.get(definition) == revision
    }


def occurrence_stopped(occurrence, mode):
    """Whether ``occurrence`` belongs to a stopped send in ``mode``."""
    return FamilySendStop.objects.filter(
        definition_id=occurrence.definition_id,
        revision_id=occurrence.revision_id,
        mode=mode,
        production_cycle=occurrence.production_cycle,
    ).exists()
