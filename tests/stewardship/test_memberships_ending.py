"""When Home asks which Ministry memberships end too early (#4152), without a
database: the times it does not ask, and what it asks with.

The count itself is SQL; ``database/test_memberships_ending_postgresql`` holds it
to the Family form.
"""

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from parishkit.stewardship.accounts import memberships_ending as ending
from parishkit.stewardship.accounts.memberships_ending import (
    EndingMemberships,
    ending_memberships,
)

FIRST = date(2054, 10, 20)
# In the campaign, which runs from October 5 to 31.
NOW = datetime(2054, 10, 10, 12, tzinfo=UTC)


class Database:
    """A stand-in connection, its own cursor, that keeps each statement's
    parameters and answers with ``answer``."""

    def __init__(self):
        self.answer = (3, FIRST)
        self.asked = []

    def cursor(self):
        """This object is its own cursor."""
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return False

    def execute(self, sql, parameters):
        """Keep the parameters of the one statement there is."""
        assert sql == ending.ENDING_SQL
        self.asked.append(parameters)

    def fetchone(self):
        """The count and the first end date."""
        return self.answer


@pytest.fixture
def database(monkeypatch):
    """The module's connection, replaced."""
    fake = Database()
    monkeypatch.setattr(ending, "connection", fake)
    return fake


def campaign(state="active", **values):
    """A campaign that asks about two Ministries, unless ``values`` say else."""
    values = {"modules": ["ministry"], "ministry_duids": [4, 9]} | values
    return SimpleNamespace(
        pk="c",
        state=state,
        active_configuration=SimpleNamespace(
            values=values,
            start_date=date(2054, 10, 5),
            end_date=date(2054, 10, 31),
            timezone="America/New_York",
        ),
    )


@pytest.mark.parametrize("state", ["scheduled", "active"])
def test_a_campaign_that_families_answer_is_asked_about_once(database, state):
    """Its own Ministries, its own list of roles that don't count, its last day."""
    current = campaign(state, ministry_inactive_roles=["Retired"], name="Example")
    assert ending_memberships(current, NOW) == EndingMemberships(3, FIRST)
    (asked,) = database.asked
    assert json.loads(asked.pop("roles")) == {"ministry_inactive_roles": ["Retired"]}
    assert asked == {
        "campaign": "c",
        "ministries": ["4", "9"],
        "first_day": date(2054, 10, 5),
        "last_day": date(2054, 10, 31),
    }


@pytest.mark.parametrize(
    "current",
    [
        None,
        campaign("draft", modules=["census"]),
        campaign("draft", ministry_duids=[]),
        campaign("closed"),
        campaign("archived"),
        campaign(modules=["census"]),
        campaign(ministry_duids=[]),
    ],
    ids=[
        "none",
        "a draft without the module",
        "a draft without Ministries",
        "closed",
        "archived",
        "no module",
        "no Ministries",
    ],
)
def test_otherwise_nothing_is_read(database, current):
    """No line and no query."""
    assert ending_memberships(current, NOW) is None
    assert database.asked == []


@pytest.mark.parametrize(
    ("now", "counts"),
    [
        # 31 days before the start, then 30, by midnight in New York.
        (datetime(2054, 9, 5, 3, 59, tzinfo=UTC), False),
        (datetime(2054, 9, 5, 4, tzinfo=UTC), True),
        # Late, but it can still go live, until its last day is over.
        (datetime(2054, 10, 6, 12, tzinfo=UTC), True),
        (datetime(2054, 11, 1, 3, 59, tzinfo=UTC), True),
        (datetime(2054, 11, 1, 4, tzinfo=UTC), False),
    ],
)
def test_a_draft_counts_from_thirty_days_before_its_start(database, now, counts):
    """Until its end, by the campaign's own days (#4170); otherwise no query."""
    found = ending_memberships(campaign("draft"), now)
    assert found == (EndingMemberships(3, FIRST) if counts else None)
    assert len(database.asked) == counts


def test_a_draft_without_dates_is_not_asked_about(database):
    """There is no start to be near, or no last day to end before."""
    for name in ("start_date", "end_date"):
        draft = campaign("draft")
        setattr(draft.active_configuration, name, None)
        assert ending_memberships(draft, NOW) is None
    assert database.asked == []


def test_no_membership_that_ends_is_no_line(database):
    """Zero is nothing to say."""
    database.answer = (0, None)
    assert ending_memberships(campaign(), NOW) is None
