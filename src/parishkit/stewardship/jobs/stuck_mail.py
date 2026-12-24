"""The one rule for an email that nothing will send without a person (#3734).

An email's delivery is a background task that prepares it and hands it to
the mail service, retrying by itself a few times. When its last try fails
before the mail service took the email, the task ends (``failed``) but the
stored email keeps the state it waited in: ``pending`` or ``retry_wait``.
Nothing sends it then unless an Administrator chooses Try again now on its
page, which adds a newer run to the task's chain.

So an email is *stuck* when its state is one of ``WAITING_STATES`` and the
newest run of its delivery task failed. Every place that shows an email,
counts emails or offers an action for one reads a stuck email as Failed
through this module (admin-portal spec, "Emails that failed before they were
sent"); the stored states, the retries and what is sent are not affected.
An email whose newest run is queued, running or waiting to retry is still
sending, and so is one whose worker was lost (``abandoned``), which recovery
retries or fails by itself.

The rule is spelled three ways, for the three kinds of reader:
``is_stuck`` for values already read, ``stuck`` and ``shown_state`` for ORM
queries, and ``STUCK_SQL`` and ``SHOWN_STATE_SQL`` for raw statements. Each
reads the email's own state first, so only the few waiting emails cost a
look at their newest run: one probe of the unique
``(root_id, retry_sequence)`` index.
"""

from django.db.models import Case, CharField, F, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.db.models.lookups import Exact

# The states an email waits in before the mail service has it.
WAITING_STATES = ("pending", "retry_wait")
# What a stuck email reads as in place of its stored state: a word for the
# label tables and the templates, never stored.
STUCK = "stuck"

# Whether the message ``{m}`` is stuck. Never NULL: a message with no task
# is not stuck.
STUCK_SQL = (
    "({m}.state IN ('pending','retry_wait') AND coalesce("
    "(SELECT run.state FROM stewardship_task_run run "
    "WHERE run.root_id={m}.task_id ORDER BY run.retry_sequence DESC LIMIT 1)"
    "='failed',false))"
)
# The message ``{m}``'s state as it is shown: ``stuck``, or its own.
SHOWN_STATE_SQL = "CASE WHEN " + STUCK_SQL + " THEN 'stuck' ELSE {m}.state END"


def is_stuck(state, task_state):
    """Whether an email in ``state`` is stuck, its newest run in ``task_state``."""
    return state in WAITING_STATES and task_state == "failed"


def stuck(prefix=""):
    """The rule as a filter on outbox messages, or on rows naming one.

    ``prefix`` is the path to the message from the row (``outbox__``).
    """
    from .models import TaskRun

    newest = (
        TaskRun.objects.filter(root_id=OuterRef(prefix + "task_id"))
        .order_by("-retry_sequence")
        .values("state")[:1]
    )
    # Coalesce, so that a message with no run is "not stuck" rather than
    # unknown, which a negated filter would drop.
    failed = Exact(
        Coalesce(Subquery(newest), Value(""), output_field=CharField()),
        Value("failed"),
    )
    return Q(**{prefix + "state__in": WAITING_STATES}) & Q(failed)


def shown_state(prefix=""):
    """The email's state as it is shown: ``STUCK``, or its own."""
    return Case(
        When(stuck(prefix), then=Value(STUCK)),
        default=F(prefix + "state"),
        output_field=CharField(),
    )
