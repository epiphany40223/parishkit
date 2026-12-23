"""Bounded schedule-level impact counts without reading Family or email content."""

import hashlib
import json

from django.db import connection

from parishkit.stewardship.jobs.send_progress import PREPARATION_FAILED_SQL
from parishkit.stewardship.jobs.stuck_mail import STUCK_SQL

# How many of a schedule's ``cancellable`` occurrences (row ``v`` of the
# work summary) wait for an email that nothing will send without a person:
# one stuck before it was sent, or one whose preparation failed for good
# (``stuck_mail`` and ``send_progress``, #3734 and #3741). The view counts
# them with the work that is still to come. An occurrence without an email
# whose chain holds a running or abandoned run is ``blocking`` there, so it
# is left out here. A stuck email whose last decision was the outbox's
# ``retry_idempotent`` is ``blocking`` there too but is counted here: no
# code makes that decision now, and ``status`` tests blocking work first, so
# at worst the review would count it as failed. Only the current revision's
# pending and running occurrences are read, through the definition index, each
# with the same few index probes the view makes.
_STUCK = (
    "SELECT count(*) AS stuck FROM stewardship_schedule_occurrence l "
    "WHERE v.cancellable>0 AND l.definition_id=v.definition_id "
    "AND l.revision_id=v.revision AND l.state IN ('pending','running') "
    "AND (EXISTS (SELECT 1 FROM stewardship_outbox_message m "
    "WHERE m.id=l.outbox_id AND " + STUCK_SQL.format(m="m") + ") "
    "OR (l.state='pending' AND coalesce(("
    + PREPARATION_FAILED_SQL.format(mode="l.mode", campaign="v.campaign_id")
    + " LIMIT 1),false) AND NOT EXISTS (SELECT 1 FROM stewardship_task_run t "
    "JOIN stewardship_task_run w ON w.root_id=t.root_id "
    "WHERE t.id=l.task_id AND w.state IN ('running','abandoned'))))"
)


def work_summary(campaign_id):
    """Capture aggregate monotonic versions and exact current-revision work counts.

    Every occurrence/task mutation increments its version. Count plus version
    sums therefore invalidates a preview when that retained corpus changes,
    without materializing per-Family rows. Purge is separately fenced by the
    campaign work scope; ordinary schedule work cannot delete these records.
    The database's counts-only boundary shares the exact reconciliation rules
    without exposing recipients, renders or substitutions to the web process.
    Outbox and complete retry-chain versions also invalidate stale previews.
    """
    return _read(campaign_id)


def shown_summary(campaign_id):
    """``work_summary`` as a page shows it: each schedule also has ``stuck``.

    ``stuck`` is the part of ``cancellable`` that failed before it was sent
    (``_STUCK``), so a page can call it Failed rather than still sending. It
    is only shown: a change still replaces those sends, what blocks a change
    is unaffected, and ``fingerprint`` leaves it out. One statement, for the
    web login only (the installer and the scheduler may not read the emails).
    """
    return _read(
        campaign_id,
        ", least(s.stuck,v.cancellable) AS stuck",
        " CROSS JOIN LATERAL (" + _STUCK + ") s",
    )


def _read(campaign_id, added="", join=""):
    """The work summary's counts by schedule ID, with the ``added`` column."""
    rows = {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT v.definition_id, v.revision, v.definition_version, "
            "v.occurrences, v.versions, v.task_versions, v.outbox_versions, "
            "v.outboxes, v.blocking, v.cancellable, v.failed, v.delivered, "
            "v.covered" + added + " "
            "FROM public.stewardship_schedule_work_summary v" + join + " "
            "WHERE v.campaign_id=%s",
            [campaign_id],
        )
        columns = [column[0] for column in cursor.description][2:]
        for identifier, revision, *counts in cursor.fetchall():
            rows[str(identifier)] = {
                "revision": str(revision),
                **dict(zip(columns, map(int, counts), strict=True)),
            }
    return rows


def still_waiting(counts):
    """The planned work still to come: ``cancellable`` without the stuck part."""
    return counts.get("cancellable", 0) - counts.get("stuck", 0)


def all_failed(counts):
    """The sends that failed, those that failed before they were sent included."""
    return counts.get("failed", 0) + counts.get("stuck", 0)


def fingerprint(domain_fingerprint, summary, *more):
    """A signed preview binds domain scope and the exact aggregate work generation.

    ``summary`` is ``work_summary``'s or ``shown_summary``'s: both give the
    same answer, since ``stuck`` only words what the versions already bind. ``more`` is
    any further work the caller binds with it (the report emails' reviews).
    """
    bound = {
        key: {name: value for name, value in counts.items() if name != "stuck"}
        for key, counts in summary.items()
    }
    return hashlib.sha256(
        json.dumps([domain_fingerprint, bound, *more], sort_keys=True).encode()
    ).hexdigest()
