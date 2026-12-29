"""The database tests' wait for the daily refresh, by a fake clock (#4208)."""

from datetime import UTC, datetime, timedelta

import pytest

from .database.daily_refresh import wait_until_past


@pytest.mark.parametrize(
    "start, slept",
    [
        # 02:00 in New York is 07:00 UTC in winter and 06:00 UTC in summer.
        ("2026-12-29T06:58:59", []),
        ("2026-12-29T06:59:00", [61]),
        ("2026-12-29T06:59:45", [16]),
        ("2026-12-29T07:00:00", []),
        ("2026-12-29T02:00:00", []),
        ("2026-07-01T05:59:45", [16]),
        ("2026-07-01T06:59:45", []),
        # The night the clocks skip 02:00: the wait ends at 03:00.
        ("2027-03-14T06:59:45", [16]),
    ],
)
def test_only_a_start_in_the_last_minute_waits(start, slept):
    """It ends after the refresh fell due, and says once that it waits."""
    now, naps, said = [datetime.fromisoformat(start).replace(tzinfo=UTC)], [], []

    def sleep(seconds):
        """Move the fake clock instead of waiting."""
        naps.append(seconds)
        now[0] += timedelta(seconds=seconds)

    wait_until_past(lambda: now[0], said.append, sleep=sleep)
    assert naps == slept
    assert len(said) == len(slept)
    assert all("not hung: waiting" in line and "02:00" in line for line in said)


def test_a_sleep_that_ends_early_is_followed_by_another():
    """PostgreSQL's clock decides, not how long the machine thinks it slept."""
    times = [datetime(2026, 12, 29, 6, 59, second, tzinfo=UTC) for second in (30, 58)]
    times.append(datetime(2026, 12, 29, 7, 0, 1, tzinfo=UTC))
    naps = []
    wait_until_past(iter(times).__next__, lambda text: None, sleep=naps.append)
    assert naps == [31, 3]
