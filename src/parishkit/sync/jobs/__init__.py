"""The job runner (#2214): what runs, when, and what each run did.

See ``docs/specs/sync/jobs/spec.md``. So far it holds the tables
(``models``), the schedules (``schedule``), the values each job has in force
(``catalog``), the dataset graph (``graph``), the queue (``queue``), and for
the process a step runs in, what its job is given (``context``, and the data
jobs share, ``datasets``), what it reports (``protocol``, ``traces``,
``errors``) and the thread that starts, watches and stops it (``supervise``).
Nothing calls the queue or starts such a thread yet: the scheduler will.

The spec's answers marked "Proposed" each live in one place: the schedule's
forms in ``schedule.parse``, a missed time in ``queue.take_turn`` and
``queue.note_interruption``, with its limits at the top of ``queue``, the limits
of datasets at the top of ``datasets``, and the two limits below.
"""

from datetime import timedelta

# How long a Preview's results are kept, as they name people (Q3).
PREVIEW_RESULTS_KEPT = timedelta(hours=24)
# How long an update waits for the steps in flight (Q4).
DRAIN_LIMIT = timedelta(minutes=10)
