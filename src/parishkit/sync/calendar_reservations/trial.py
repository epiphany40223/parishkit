"""The hold on real answers, until one has shown that no guest is lost (spec,
"The first real request").

Sync answers with a list of guests that has the calendar alone. If Google took
it for the whole list, all others would be removed from the event. So Sync sends
one answer, in one calendar, and then no more, until the Administrator's made-up
event has shown that they all stay.

As the module runs every 15 minutes, the answer is marked as used before it is
sent, with the number of the saved settings (``use``). Another needs somebody who
changes the settings and saves them. An upgrade of the settings gives them a new
number as well, so leave the module's ``config_version`` while this holds.

To end this, set ``TRIAL`` to False: nothing else has to change.
"""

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
    it was before."""
    if not TRIAL:
        return
    if told := used(ctx):
        raise StepFailed(told)
    ctx.state.set(KEY, ctx.config_revision)


def give_back(ctx: Context) -> None:
    """Take the mark away, as Google surely didn't take the answer."""
    if TRIAL:
        ctx.state.delete(KEY)
