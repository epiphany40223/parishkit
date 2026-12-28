"""Run the other due jobs between the batches of a preparation (#4114).

One worker process takes the general queue, one job at a time. While the
invitations or reminders are prepared (jobs/family_mail_bulk.py), each of their
hints keeps it busy for 30 seconds, and there are more of them than it can use.
So the hint of an export or an alert nearly always expired unread, and the job
waited until every email was prepared: the fault of #4104 in another queue.

The cure is the same, ``waiting_mail.Turns``: before each batch the process
looks which other jobs are due and runs them one at a time by the ordinary
path. While a preparation is due, a job whose own hint is read counts against
the same share of the time (``Turns.hinted``). Else long jobs, one after
another, could let every hint of the preparation expire.

Every kind of job of this queue takes part. Some matter to the preparation
itself (the campaign's close, the catch-up after its start), somebody waits for
most others, and the housekeeping runs once an hour or a day. ParishSoft's jobs
are not in this queue: they have their own, and mostly their own process.
"""

from django.db import connection

from .dispatch import _CLAIMABLE
from .models import TaskRun

# Most jobs one turn looks at: enough for one of every kind there is.
TURN_JOBS = 40

WAITING_SQL = """
SELECT id, task_type,
  row_number() OVER (PARTITION BY task_type ORDER BY not_before, id) AS place
FROM stewardship_task_run
WHERE state IN ('queued', 'retry_wait') AND not_before <= clock_timestamp()
  AND task_type = ANY(%s) AND id <> ALL(%s::uuid[])
ORDER BY place, not_before, id
LIMIT %s
"""


def preparing():
    """Whether a preparation is due, held or not; read without a lock."""
    return TaskRun.objects.filter(_CLAIMABLE, task_type="family_mail_prepare").exists()


def waiting(kinds, drained, left=()):
    """Due jobs of ``kinds``, but not the ``drained`` ones or the ids ``left``.

    Returns the same rows as ``waiting_mail.waiting``, and like it takes no
    lock: the claim decides.
    """
    others = sorted(set(kinds) - set(drained))
    with connection.cursor() as cursor:
        cursor.execute(WAITING_SQL, [others, list(left), TURN_JOBS])
        return cursor.fetchall()
