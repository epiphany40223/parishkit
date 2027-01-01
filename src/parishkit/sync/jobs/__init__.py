"""The job runner (#2214): what runs, when, and what each run did.

See ``docs/specs/sync/jobs/spec.md``. So far it holds the tables
(``models``), the schedules (``schedule``), the values each job has in force
(``catalog``), the dataset graph (``graph``) and the queue (``queue``).
Nothing here starts a process, a thread or a timer, and nothing calls the
queue yet: the scheduler will.

The spec's answers marked "Proposed" each live in one place: the schedule's
forms in ``schedule.parse``, a missed time in ``queue.due_jobs``, and the two
limits below.
"""

from datetime import timedelta

# How long a Preview's results are kept, as they name people (Q3).
PREVIEW_RESULTS_KEPT = timedelta(hours=24)
# How long an update waits for the steps in flight (Q4).
DRAIN_LIMIT = timedelta(minutes=10)
