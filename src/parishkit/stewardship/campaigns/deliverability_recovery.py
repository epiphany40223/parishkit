"""Make an email that ended unsent again, only from a new durable eligibility edge.

An invitation that failed or was skipped, or a reminder that was skipped before any
try to send it (#4056), once its Family can be emailed again.

The ordinary Family planner owns the full group transaction, lifecycle admission
and scheduler fence. This helper never revives old work, covers a semantic slot,
creates provider work or interprets unknown acceptance as failure.
"""

from django.db import connection

from parishkit.stewardship.jobs.outbox_models import OutboxMessage

from .credential_models import FamilyEligibilityChange
from .schedule_models import ScheduleOccurrence
from .schedules import occurrence_key
from .work_locks import require_work_order

# Why planning skips an email that the Family could not be sent: every address
# is set aside, or the Family is missing (or has no address at all). Only an
# email skipped for one of these is ever made again.
UNREACHABLE = frozenset({"no_deliverable_recipient", "family_ineligible"})

# The newer attempts ``rn`` (of definition ``rd``) that planning made
# (``prepare_recovery``) of the Production invitation whose outbox message id is the
# SQL expression ``{message}``. It compares exactly what planning and dispatch do:
# attempts of another revision don't count, since a schedule can go back to an earlier
# one. A reader may add conditions on them. Rows the web login reads.
NEWER_INVITATIONS_SQL = (
    "SELECT 1 FROM stewardship_schedule_occurrence ro "
    "JOIN stewardship_schedule_definition rd ON rd.id=ro.definition_id "
    "JOIN stewardship_schedule_occurrence rn ON rn.revision_id=ro.revision_id "
    "AND rn.mode=ro.mode AND rn.target=ro.target AND rn.slot=ro.slot "
    "AND rn.production_cycle=ro.production_cycle "
    "AND rn.recovery_generation>ro.recovery_generation "
    "WHERE ro.outbox_id={message} AND rd.kind='initial' AND ro.mode='production'"
)
# Whether there is one, whatever became of it (#4454). Planning and dispatch look only
# at the newest attempt of a revision (``plan_family``'s ``existing``), so the older
# email, sent again, would wait until the campaign closes and never go out. Worse,
# while it waits the database admits no further attempt
# (stewardship_initial_recovery_valid_v1): if the newer one is cancelled and the Family
# returns, the Family would get none.
MESSAGE_REMADE_SQL = "EXISTS (" + NEWER_INVITATIONS_SQL + ")"


def message_remade(message_id):
    """Whether an invitation email has a newer one (``MESSAGE_REMADE_SQL``).

    False for any other email. Planning makes the newer one under the work-order
    lock, so the answer holds for a caller that has it.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT " + MESSAGE_REMADE_SQL.format(message="%s"), [message_id]
        )
        return cursor.fetchone()[0]


def reminder_can_return(previous, definitions, *, soon, invited_before):
    """Whether a skipped reminder may be made again for its Family (#4056).

    Beyond what an invitation needs, since a reminder is worth less than the
    risk of sending one twice, or one that must not go:

    - planning skipped it because the Family could not be emailed, and no
      email of this reminder, of any version, was ever tried: a sent, refused,
      failed or uncertain one never comes back, nor one that the bulk send
      took up and let go unsent, since a try is counted before the mail
      service is asked;
    - no later reminder replaces it: none is due by ``soon`` (the current time
      plus PREPARE_AHEAD, within which two reminders merge into the later one),
      and none, removed or not, has work for the Family already, whatever
      became of it;
    - the Family had its invitation before this reminder's time
      (``invited_before``, given that time), as the rule of #2563 asks.

    ``definitions`` are the campaign's current ones. The caller applies the
    rules that every reminder has: a live stop, an answer, the No-reminders
    WorkGroup, a restore's hold and the campaign's end.
    ``stewardship_initial_recovery_valid_v1`` refuses a row that breaks these.
    """
    if previous.state != "skipped" or previous.reason not in UNREACHABLE:
        return False
    mine = (previous.due_at, previous.definition_id)
    if any(
        row.kind == "reminder"
        and row.pk != previous.definition_id
        and mine < (row.current_revision.due_at, row.pk)
        and row.current_revision.due_at <= soon
        for row in definitions
    ):
        return False
    outboxes = []
    for definition_id, state, outbox_id, due_at in ScheduleOccurrence.objects.filter(
        definition__kind="reminder",
        mode=previous.mode,
        target=previous.target,
    ).values_list("definition_id", "state", "outbox_id", "due_at"):
        if definition_id != previous.definition_id:
            if mine < (due_at, definition_id):
                return False
        elif state != "skipped":
            return False
        elif outbox_id is not None:
            outboxes.append(outbox_id)
    if (
        outboxes
        and OutboxMessage.objects.filter(pk__in=outboxes, attempt__gt=0).exists()
    ):
        return False
    return invited_before(previous.due_at)


def prepare_recovery(previous, *, family_id, worker_id, correlation_id, pause_version):
    """Return a fresh generation-bound attempt, or the untouched terminal row.

    For an invitation, or a reminder that ``reminder_can_return`` allows.
    History is written atomically with source promotion (and later suppression
    changes). Reading the last false state and its first subsequent true state
    avoids mistaking unrelated eligibility-history updates for recovery. Source
    changes during an unresolved attempt do not authorize another attempt after
    it eventually fails: the qualifying edge must follow its terminal outcome.
    Both owners acquire the work-order lock before their mutation statements;
    terminal rows cannot receive a metadata-only timestamp update. Comparing
    their statement timestamps therefore follows the serialized owner order.
    """
    require_work_order()
    event = recovery_event(previous, family_id)
    if event is None:
        return previous
    generation = event["family_version"]
    return ScheduleOccurrence.objects.create(
        definition_id=previous.definition_id,
        revision_id=previous.revision_id,
        mode=previous.mode,
        routing=previous.routing,
        target=previous.target,
        slot=previous.slot,
        due_at=previous.due_at,
        recovery_generation=generation,
        production_cycle=previous.production_cycle,
        occurrence_key=occurrence_key(
            previous.revision_id,
            previous.mode,
            previous.target,
            previous.slot,
            recovery_generation=generation,
            production_cycle=previous.production_cycle,
        ),
        actor_id=worker_id,
        correlation_id=correlation_id,
        pause_version=pause_version,
    )


def recovery_event(previous, family_id):
    """The Family's return to being emailable after ``previous`` ended, or None."""
    if previous.state not in {"failed", "skipped"} or (
        previous.state == "skipped" and previous.reason not in UNREACHABLE
    ):
        return None
    history = FamilyEligibilityChange.objects.filter(family_id=family_id)
    last_false = (
        history.filter(email_deliverable=False)
        .order_by("-family_version")
        .values_list("family_version", flat=True)
        .first()
    )
    if last_false is None:
        return None
    event = (
        history.filter(email_deliverable=True, family_version__gt=last_false)
        .order_by("family_version")
        .values("family_version", "created_at")
        .first()
    )
    if (
        event is None
        or event["family_version"] <= previous.recovery_generation
        or event["created_at"] <= previous.updated_at
    ):
        return None
    return event
