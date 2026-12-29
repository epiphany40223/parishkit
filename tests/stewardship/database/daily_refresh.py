"""Start no test just before the daily ParishSoft refresh falls due (#4208).

A scheduler pass asks for the refresh by PostgreSQL's real clock, also where a
test moves the campaign's. A test that begins before 02:00 and ends after it
sees one refresh more than it set up, and fails.
"""

import time
from datetime import time as clock_time
from zoneinfo import ZoneInfo

from parishkit.stewardship.source.cadence import DEFAULT_TIME

from ..configuration_factory import PARISH_TIMEZONE

# Longer than any test that counts refreshes takes, with its set-up.
MARGIN = 60


def seconds_left(now):
    """Seconds from ``now`` to today's refresh; negative once it was due."""
    local = now.astimezone(ZoneInfo(PARISH_TIMEZONE))
    due = clock_time.fromisoformat(DEFAULT_TIME)
    return (
        local.replace(hour=due.hour, minute=due.minute, second=0, microsecond=0) - local
    ).total_seconds()


def wait_until_past(clock, say, *, sleep=time.sleep):
    """Sleep past the refresh if it falls due within ``MARGIN`` by ``clock``."""
    while 0 < (left := seconds_left(clock())) <= MARGIN:
        say(
            f"not hung: waiting {left:.0f} s, until the daily refresh at "
            f"{DEFAULT_TIME} ({PARISH_TIMEZONE}) can't fall due during a test"
        )
        sleep(left + 1)
