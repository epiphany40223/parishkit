"""The job runner (#2214): what runs, when, and what each run did.

See ``docs/specs/sync/jobs/spec.md``. So far it holds the tables
(``models``), the schedules (``schedule``), the values each job has in force
(``catalog``), the dataset graph (``graph``), the queue (``queue``), and for
the process a step runs in, what its job is given (``context``, and the data
jobs share, ``datasets``), what it reports (``protocol``, ``traces``,
``errors``) and the thread that starts, watches and stops it (``supervise``).
The scheduler (``loop``) ties them together, and Sync's web worker starts it
(``parishkit.sync.scheduler``).

The spec's answers marked "Proposed" each live in one place: the schedule's
forms in ``schedule.parse``, a missed time in ``queue.take_turn`` and
``queue.note_interruption``, with its limits at the top of ``queue``, the limits
of datasets at the top of ``datasets``, the bounds of an update's wait in
``core.models``, and the limit below.
"""

from datetime import timedelta

# How long a Preview's results are kept, as they name people (Q3).
PREVIEW_RESULTS_KEPT = timedelta(hours=24)
# The largest document that a Preview takes: a module's whole settings, as JSON.
PREVIEW_DOCUMENT_BYTES = 2 * 1024 * 1024
