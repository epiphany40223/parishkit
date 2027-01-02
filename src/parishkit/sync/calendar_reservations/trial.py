"""The hold on real answers, until one has shown that no guest is lost (spec,
"The first real request").

Sync answers with a list of guests that has the calendar alone. If Google took
it for the whole list, all others would be removed from the event. So Sync sends
one answer, in one calendar, and then no more, until the Administrator's made-up
event has shown that they all stay.

As the module runs every 15 minutes, the answer is marked as used before it is
sent, with the number of the saved settings (``use``). Another needs somebody who
changes the settings and saves them. Two things can allow another unasked:

* An upgrade of the settings gives them a new number as well. So leave the
  module's ``config_version`` while this holds.
* An older copy of the database that is restored brings back its own number and
  mark. If it is from before the answer, one more may be sent.

To end this, set ``TRIAL`` to False, and take the words on it from the guide and
the spec (the spec's tasks, 4b, say how to find them).
"""

from django.db import connection

from parishkit.sync.jobs.context import Context, StepFailed
from parishkit.sync.modules import storage
from parishkit.sync.modules.table import plural

TRIAL = True
# The key under which the number of the settings is kept with which the one answer
# was sent.
KEY = "trial"
# On the module's page while it holds, and in what a run and a Preview say.
WORDS = (
    "For now Sync answers one invitation in one calendar, and then no more, until a "
    "test has shown that an answer leaves the other guests on the event."
)
USED = (
    "Sync has sent the one answer that it may send for now, or may have sent it. It "
    "sends no other until somebody changes this module's settings and saves them."
)


def too_much(calendars: int, answers: int = 0) -> str:
    """Why a run with so many calendars in its settings may not send so many
    answers, or "" if it may."""
    if not TRIAL or (calendars <= 1 and answers <= 1):
        return ""
    if calendars > 1:
        return f"{WORDS} The settings have {plural(calendars, 'calendar')}."
    return f"{WORDS} {plural(answers, 'invitation')} would be answered."


def used(ctx: Context) -> str:
    """Why no answer may be sent any more with the settings as they are saved,
    or "" if one may."""
    if not TRIAL:
        return ""
    number = ctx.config_revision
    if ctx.preview:  # its edits have no number
        number = storage.newest_number(ctx.module)
    missing = object()
    mark = ctx.state.get(KEY, missing)
    return USED if mark is not missing and mark == number else ""


def use(ctx: Context) -> None:
    """Mark the one answer as sent, right before it is. Raises ``StepFailed`` if
    it was before.

    No power cut can undo the mark once this returns, as it could what a job
    stores otherwise: the settings' ``synchronous=NORMAL`` lets the last commits
    be lost. ``queue.flushed`` does the same for a step's start, but only the
    jobs may use the queue.
    """
    if not TRIAL:
        return
    if told := used(ctx):
        raise StepFailed(told)
    # SQLite takes the setting only outside a transaction. A step is in none;
    # most tests are.
    wrapped = connection.in_atomic_block
    if not wrapped:
        synchronous("FULL")
    try:
        ctx.state.set(KEY, ctx.config_revision)
    finally:
        if not wrapped:
            synchronous("NORMAL")


def synchronous(level: str) -> None:
    """How far this connection's commits wait for the disk."""
    with connection.cursor() as cursor:
        cursor.execute(f"PRAGMA synchronous={level}")


def give_back(ctx: Context) -> None:
    """Take the mark away, as Google surely didn't take the answer."""
    if TRIAL:
        ctx.state.delete(KEY)
