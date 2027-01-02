"""The hold on real answers, until one has shown that no guest is lost (spec,
"The first real request").

Sync answers with a list of guests that has the calendar alone. If Google took
it for the whole list, all others would be removed from the event. So a run
answers one invitation in one calendar at most, whatever the settings are, until
the Administrator's made-up event has shown that they all stay.

To end this, set ``TRIAL`` to False: nothing else has to change.
"""

from parishkit.sync.modules.table import plural

TRIAL = True
# On the module's page while it holds, and in what a run and a Preview say.
WORDS = (
    "For now a run answers one invitation in one calendar at most, until a test has "
    "shown that an answer leaves the other guests on the event."
)


def too_much(calendars: int, answers: int = 0) -> str:
    """Why a run with so many calendars in its settings may not send so many
    answers, or "" if it may."""
    if not TRIAL or (calendars <= 1 and answers <= 1):
        return ""
    if calendars > 1:
        return f"{WORDS} The settings have {plural(calendars, 'calendar')}."
    return f"{WORDS} {plural(answers, 'invitation')} would be answered."
