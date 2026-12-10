"""Say on a page that ParishSoft's data changed mid-download (#2911).

A ParishSoft read that sees the data change while it pages through it
(``shifted_scan``) is not used, and is retried a few times by itself. The
Administrator decided on 2026-12-09 that the pages showing such a run (the
campaign wizard's Load ParishSoft data, Finishing setup's final load, a
refresh's Background task and Refresh from ParishSoft, and the refresh
health notice) must say so plainly, and while retrying say which attempt
comes next out of how many ("attempt n of m").

The cause is not on the task row: it is in the run's newest failure entry
in the operational log (``source.failures.failure_context``), written in
the same transaction as the run's retry or failure. ``changed_notice``
reads that one entry and returns what the pages show, or None for any
other failure, so every other failure keeps its current wording. n and m
come from the entry's ``attempt`` and ``attempt_limit``: for a refresh
``attempt`` counts only the claims that reached ParishSoft
(``outcomes.counted_attempt``), which the task row's own attempt counter
does not, since it also counts claims held before any read.

One shifted-read check is not data changing at all: a dangling reference
(``REFERENCE``), a ParishSoft record pointing to a Family, Member or
Ministry that ParishSoft's own lists do not include. It passes on retry
when someone added a record mid-download, but a record that really points
nowhere (a roster entry for a removed Member, say, or a gift recorded to
a deleted or merged Family under a key that reaches several
organizations; with one, giving attaches such a gift to no Family, #2921)
fails every attempt until it is corrected in ParishSoft. Its notice says
that instead (``REFERENCE_CAUSE``), and once every attempt failed, that
it can be passing but a lasting one is a record to correct, which System
logs names (``REFERENCE_ADVICE``). The page does not show the record
itself: the cause is kept short, since the regions reserve room for their
longest wording in every state. Finishing setup's final load runs before
System logs opens (setup routes an Admin only to its wizard and task
pages), so its advice names the service logs, which the operator reads
(``REFERENCE_FINAL_ADVICE``), and its Background task page drops the
usual pointer to System logs (``final``).

Every other retrying ParishSoft read keeps the general retry explanation,
but its attempt number is the one its retry allowance counts
(``counted_retry``, #2916), so "This is attempt n" and "Attempts so far:
n" count as the allowance does: for a refresh, from the same log entry
(the one entry ``settled_entry`` reads serves both), its attempt rows
for a hold, and recovery's count for a lost worker.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from parishkit.stewardship.web.presentation import instant

CHANGED = "shifted_scan"
# The one shifted-read check that is not data changing mid-download: a
# Member contact list that looks cut short against the last full load,
# which a lasting ParishSoft change can cause too (it then needs the drop
# limit override, not a quiet moment), so it keeps the general wording.
NOT_CHANGED = "contact_list_short"
# The shifted-read check whose notice has its own words: a record pointing
# to one ParishSoft's own lists do not include (#2911).
REFERENCE = "dangling_reference"
# The run's state and its last action whose newest failure entry is its
# cause: waiting to retry after a retryable failure, or failed for good. A
# run that recovery retried or failed after a lost worker has an older
# failure entry, which is not why it is waiting or failed now.
EXPLAINED = {
    "retry_wait": ("retryable_failure", "retry"),
    "failed": ("permanent_failure", "failed"),
}
# The window around the run's last change (``updated_at``, stamped with
# its statement's time) in which the failure entry that settled it was
# written: in the same transaction, stamped with the transaction's start,
# so a little before. The bound keeps the read to a few rows of the log's
# time index; the newest entry in it is the one that settled the run.
BEFORE = timedelta(minutes=5)
AFTER = timedelta(minutes=1)

# The page's cause line, the same on every page (Administrator, 2026-12-09).
CAUSE = _(
    "ParishSoft's data changed while it was being downloaded, so this "
    "download was not used."
)
# What to do once every attempt failed: the data is read again once nobody
# is changing it, by hand or by the next scheduled full refresh.
ADVICE = _(
    "Try again once nobody is editing ParishSoft, or wait for the next "
    "scheduled full refresh."
)
# The same for Finishing setup's final load (``FINAL``), which no scheduled
# refresh replaces: its way back is Load again on that page (#2506).
FINAL_ADVICE = _(
    "Once nobody is editing ParishSoft, use Load again on the Finishing setup page."
)
# A dangling reference's cause line (``REFERENCE``, #2911), shown wherever
# a page shows ``CAUSE``: a record pointing to one ParishSoft's own lists
# don't include, not data changing.
REFERENCE_CAUSE = _(
    "A ParishSoft record points to a Family, Member or Ministry that "
    "ParishSoft's own lists don't include, so this download was not used."
)
# What to do once every attempt failed on a dangling reference: it can be
# passing (a record added mid-download), but a lasting one is a record to
# correct, which System logs names; then read again. Finishing setup's
# final load, before System logs opens and with no scheduled refresh to
# replace it, asks the operator, whose service logs name the record, and
# offers Load again (#2506).
REFERENCE_ADVICE = _(
    "This can happen briefly if someone adds a record during the download. "
    "If it keeps happening, a record in ParishSoft needs correcting (System "
    "logs names it), then try again."
)
REFERENCE_FINAL_ADVICE = _(
    "This can happen briefly if someone adds a record during the download. "
    "If it keeps happening, a record in ParishSoft needs correcting (ask the "
    "operator: the service logs name it), then use Load again on the "
    "Finishing setup page."
)
# The task type of Finishing setup's final load.
FINAL = "setup_finalize"


@dataclass(frozen=True)
class ChangedNotice:
    """What a page says about a run whose data changed mid-download.

    ``retrying`` says the run waits to try again; then ``attempt`` is the
    attempt that comes next and ``limit`` how many there are (either None
    when the entry did not record them), and ``at`` when it starts, a UTC
    ISO instant for the page's browser-local time
    (``data-local-instant``). Otherwise the run failed for good, after
    ``attempts`` attempts (None when not recorded). ``final`` marks
    Finishing setup's final load, whose advice points to Load again.
    ``reference`` marks a dangling reference (``REFERENCE``), which has
    its own cause and advice.
    """

    retrying: bool
    attempt: int | None = None
    limit: int | None = None
    at: str | None = None
    attempts: int | None = None
    final: bool = False
    reference: bool = False

    @property
    def cause(self):
        """The cause line: data changed mid-download, or a dangling reference."""
        return REFERENCE_CAUSE if self.reference else CAUSE

    @property
    def advice(self):
        """What to do once every attempt failed, for this kind of read."""
        if self.reference:
            return REFERENCE_FINAL_ADVICE if self.final else REFERENCE_ADVICE
        return FINAL_ADVICE if self.final else ADVICE

    @property
    def trying(self):
        """ "Trying again (attempt n of m)", or "Trying again" without counts.

        No end mark: the page follows it with "at <time>." and the spoken
        sentence with a period.
        """
        if self.attempt is None or self.limit is None:
            return str(_("Trying again"))
        return str(_("Trying again (attempt %(attempt)d of %(limit)d)")) % {
            "attempt": self.attempt,
            "limit": self.limit,
        }

    @property
    def outcome(self):
        """After the last attempt, how many failed, or "" when not recorded."""
        if self.retrying or self.attempts is None or self.attempts < 2:
            return ""
        return ngettext(
            "The %(count)d attempt failed.",
            "All %(count)d attempts failed.",
            self.attempts,
        ) % {"count": self.attempts}

    @property
    def spoken(self):
        """The notice for a live region's announcement: no time, which the
        page shows in browser-local form only on the page itself."""
        if self.retrying:
            return f"{self.cause} {self.trying}."
        return " ".join(str(part) for part in (self.cause, self.outcome) if part)


# Stand-ins for the longest form of each notice, for the invisible copies a
# region reserves its height with (UX conventions "No layout shift"): the
# most attempts a ParishSoft read gets (outcomes.MAX_AUTOMATIC_ATTEMPTS)
# and a sample time, which the page localizes like the real one. Each has a
# dangling reference's form too (``_reference``), whose words differ, so a
# region reserves both rather than guess which wraps taller.
SAMPLES = {
    "retrying": ChangedNotice(True, attempt=5, limit=5, at="2026-12-31T23:59:59+00:00"),
    "failed": ChangedNotice(False, attempts=5),
    "retrying_reference": ChangedNotice(
        True, attempt=5, limit=5, at="2026-12-31T23:59:59+00:00", reference=True
    ),
    "failed_reference": ChangedNotice(False, attempts=5, reference=True),
}


def _moment(value):
    """A stored instant, from the task read's datetime or its ISO string."""
    if isinstance(value, str):
        value = parse_datetime(value)
    return value if isinstance(value, datetime) else None


def _count(value):
    """A recorded positive whole number, or None."""
    return value if type(value) is int and value > 0 else None


def settled_entry(task):
    """The failure entry that settled a waiting or failed read, or None.

    ``task`` maps the run's ``id``, ``state``, ``updated_at`` (a datetime
    or ISO string, as the Background task read gives it) and ``action``
    when known. Only a run waiting to retry after a retryable failure, or
    failed for good, is read: one indexed query reads its newest failure
    entry around its last change, which is the one that settled it. None
    unless that entry's outcome is the one the state implies, so a run
    that ended another way (a recovery after a lost worker, a cancel)
    never borrows an older entry. The changed-data notice
    (``notice_from``) and the counted attempt (``counted_retry``) both
    read it, so a page that shows either reads it once.
    """
    from parishkit.stewardship.audit.models import OperationalLog

    explained = EXPLAINED.get(task.get("state"))
    updated = _moment(task.get("updated_at"))
    if (
        explained is None
        or task.get("action", explained[0]) != explained[0]
        or updated is None
    ):
        return None
    context = (
        OperationalLog.objects.filter(
            created_at__gte=updated - BEFORE,
            created_at__lte=updated + AFTER,
            context__task_id=str(task["id"]),
            context__has_key="failure",
        )
        .order_by("-created_at", "-id")
        .values_list("context", flat=True)
        .first()
    )
    if type(context) is not dict or context.get("outcome") != explained[1]:
        return None
    return context


def changed_notice(task):
    """The changed-data notice for one ParishSoft read run, or None.

    ``task`` is as ``settled_entry`` takes it, plus ``not_before`` while
    it waits to retry and ``type`` when known (``FINAL`` gives the final
    load's advice). Reads the run's settling failure entry
    (``settled_entry``) and words it (``notice_from``).
    """
    return notice_from(task, settled_entry(task))


def notice_from(task, context):
    """The changed-data notice from a run's settling failure entry, or None.

    ``context`` is ``settled_entry(task)``. None unless that entry is
    ``shifted_scan`` (but not ``NOT_CHANGED``). An entry whose check is
    ``REFERENCE`` gives a dangling reference's notice.
    """
    if (
        context is None
        or context.get("failure") != CHANGED
        or context.get("shift") == NOT_CHANGED
    ):
        return None
    attempt = _count(context.get("attempt"))
    reference = context.get("shift") == REFERENCE
    if context.get("outcome") == "failed":
        return ChangedNotice(
            False,
            attempts=attempt,
            final=task.get("type") == FINAL,
            reference=reference,
        )
    limit = _count(context.get("attempt_limit"))
    following = attempt + 1 if attempt is not None else None
    if following is not None and limit is not None and following > limit:
        following = limit = None
    at = _moment(task.get("not_before"))
    return ChangedNotice(
        True,
        attempt=following,
        limit=limit if following is not None else None,
        at=instant(at) if at is not None and at.utcoffset() is not None else None,
        reference=reference,
    )


@dataclass(frozen=True)
class CountedAttempt:
    """The attempt number a pending ParishSoft read's page shows (#2916).

    ``attempt`` is the attempt so far (waiting to retry; 0 when only held
    claims came before) or the current one (otherwise); ``limit`` is how
    many automatic attempts the read gets, or None once the attempt is
    past it (a held read can be, as holds never fail it).
    """

    attempt: int
    limit: int | None = None


def counted_retry(task, restart, entry=None):
    """The attempt a pending ParishSoft read's allowance counts, or None.

    ``task`` maps the run's ``id``, ``type``, ``state`` and ``attempt``;
    ``restart`` is its newest restart-causing event
    (``jobs.task_wording.last_restart``: ``action``, ``version``,
    ``created_at``, ``attempt``, ``fence``), or None; ``entry`` is the
    run's ``settled_entry``, which the page has already read while it
    waits to retry. A run claimed again since its restart (a raw attempt
    above the event's) is on the next counted attempt; otherwise the page
    shows the restarted claim's own.

    The task row's ``attempt`` goes up on every claim, held ones included.
    Finishing setup's final load (``FINAL``) counts exactly that: a failure
    and its recovery both count the raw attempt, holds included, so its
    own count shows. A refresh counts only claims that reached ParishSoft
    (``outcomes.counted_attempt``, #386), so its number comes from:

    - a retryable failure's log entry (one indexed query once claimed
      again; the page's own entry while waiting): its ``attempt``, which
      the allowance counted; for a hold, whose entry records the raw count
      (its back-off uses it) and no limit, how many of the run's claims
      had reached ParishSoft by then (``outcomes.reached_claims``, one
      indexed count);
    - a lost worker (``lease_expired``, ``recovery_retry``): the attempt
      recovery counts for the claim it lost, the one before the expiry's
      fence (``outcomes.counted_claim``, as ``outcomes.recovery_plan``).

    Every number is out of the refresh's allowance
    (``outcomes.MAX_AUTOMATIC_ATTEMPTS``, or the entry's ``attempt_limit``)
    while within it. None, for the task row's own count, when no such entry
    is found.
    """
    from parishkit.stewardship.audit.models import OperationalLog

    from . import outcomes

    if restart is None:
        return None
    limit = outcomes.MAX_AUTOMATIC_ATTEMPTS
    claimed = task["attempt"] > restart["attempt"]
    if task.get("type") == FINAL:
        attempt = task["attempt"]
    elif restart["action"] != EXPLAINED["retry_wait"][0]:
        # The expiry fenced the lost claim: lease_expired adds one to the
        # fence, and recovery_retry keeps it.
        attempt = outcomes.counted_claim(
            task["id"], restart["attempt"], restart["fence"] - 1
        ) + int(claimed)
    else:
        if claimed:
            at = _moment(restart.get("created_at"))
            entry = (
                None
                if at is None
                else OperationalLog.objects.filter(
                    created_at__gte=at - BEFORE,
                    created_at__lte=at + AFTER,
                    context__task_id=str(task["id"]),
                    context__version=restart.get("version"),
                    context__has_key="failure",
                )
                .order_by("-created_at", "-id")
                .values_list("context", flat=True)
                .first()
            )
        if type(entry) is not dict or entry.get("outcome") != "retry":
            return None
        if "attempt_limit" in entry:
            attempt = _count(entry.get("attempt"))
            if attempt is None:
                return None
            limit = _count(entry.get("attempt_limit"))
        else:
            # A hold (failures.failure_context records no limit for one).
            attempt = outcomes.reached_claims(task["id"], restart["fence"])
        attempt += int(claimed)
    return CountedAttempt(
        attempt, limit if limit is not None and attempt <= limit else None
    )
