"""When Home asks which Ministry memberships end too early (#4152), without a
database: the times it does not ask, and what it asks with.

The count itself is SQL; ``database/test_memberships_ending_postgresql`` holds it
to the Family form.
"""

import json
from datetime import date
from types import SimpleNamespace

import pytest

from parishkit.stewardship.accounts import memberships_ending as ending
from parishkit.stewardship.accounts.memberships_ending import (
    EndingMemberships,
    ending_memberships,
)

FIRST = date(2054, 10, 20)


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
            values=values, end_date=date(2054, 10, 31), timezone="America/New_York"
        ),
    )


@pytest.mark.parametrize("state", ["scheduled", "active"])
def test_a_campaign_that_families_answer_is_asked_about_once(database, state):
    """Its own Ministries, its own list of roles that don't count, its last day."""
    current = campaign(state, ministry_inactive_roles=["Retired"], name="Example")
    assert ending_memberships(current) == EndingMemberships(3, FIRST)
    (asked,) = database.asked
    assert json.loads(asked.pop("roles")) == {"ministry_inactive_roles": ["Retired"]}
    assert asked == {
        "campaign": "c",
        "ministries": ["4", "9"],
        "last_day": date(2054, 10, 31),
    }


@pytest.mark.parametrize(
    "current",
    [
        None,
        campaign("draft"),
        campaign("closed"),
        campaign("archived"),
        campaign(modules=["census"]),
        campaign(ministry_duids=[]),
    ],
    ids=["none", "draft", "closed", "archived", "no module", "no Ministries"],
)
def test_otherwise_nothing_is_read(database, current):
    """No line and no query."""
    assert ending_memberships(current) is None
    assert database.asked == []


def test_no_membership_that_ends_is_no_line(database):
    """Zero is nothing to say."""
    database.answer = (0, None)
    assert ending_memberships(campaign()) is None
