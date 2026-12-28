"""When Home counts the Ministries with no leader (#3801) and the new leaders
without a user (#4064), without a database.

The counts themselves are SQL (``database/test_ministries_without_leader_postgresql``
holds them to Leaders by Ministry and Leaders to add); these are the times they
are not asked, which cost Home no query, and what they are asked with.
"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from parishkit.stewardship.accounts import ministries_without_leader as counting
from parishkit.stewardship.accounts.ministries_without_leader import (
    home_leader_counts,
    roles_nobody_holds,
)

NOW = datetime(2054, 10, 8, 12, tzinfo=UTC)


class Database:
    """A stand-in connection and transaction that records each statement and
    answers 3 and 2."""

    def __init__(self):
        self.answer = (3, 2)
        self.asked = []
        self.statements = []

    def atomic(self, *, savepoint):
        """Home's own transaction is joined, never a savepoint in it."""
        assert savepoint is False
        return self

    def cursor(self):
        """This object is its own cursor."""
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return False

    def execute(self, sql, parameters=None):
        """Keep the statement, and the parameters of one that has any."""
        self.statements.append(sql)
        if parameters is not None:
            self.asked.append(parameters)

    def fetchone(self):
        """The counts, or a test's own row."""
        return self.answer


@pytest.fixture
def database(monkeypatch):
    """The module's connection and transaction, replaced."""
    fake = Database()
    monkeypatch.setattr(counting, "connection", fake)
    monkeypatch.setattr(counting, "transaction", fake)
    return fake


def campaign(state="active", **values):
    """A campaign that asks about two Ministries, unless ``values`` say else."""
    values = {"modules": ["ministry"], "ministry_duids": [4, 9]} | values
    return SimpleNamespace(
        state=state, active_configuration=SimpleNamespace(values=values)
    )


@pytest.mark.parametrize("state", ["scheduled", "active", "closed"])
def test_a_campaign_whose_requests_can_wait_is_counted_in_one_query(database, state):
    """Its Ministries, and no saved leader roles: SQL has the default. A closed
    campaign's requests are still being decided. JIT is off for the count."""
    assert home_leader_counts(campaign(state), NOW) == (3, 2)
    (asked,) = database.asked
    assert asked["ministries"] == ["4", "9"]
    assert json.loads(asked["asks"]) == [{"roles": {}, "ministries": ["4", "9"]}]
    assert database.statements == ["SET LOCAL jit = off", counting.HOME_SQL]


def test_a_draft_counts_only_its_new_leaders(database):
    """The parish enters its leaders then; its Ministries are still being chosen.
    New is the week that Home's Ministry changes show."""
    assert home_leader_counts(campaign("draft"), NOW) == (0, 2)
    (asked,) = database.asked
    assert asked["new_since"] == NOW - timedelta(days=7)


def test_the_campaigns_own_leader_roles_are_sent_alone(database):
    """The campaign's saved list decides; its other settings stay here."""
    home_leader_counts(
        campaign(ministry_leader_roles=["Coordinator"], name="Example"), NOW
    )
    (ask,) = json.loads(database.asked[0]["asks"])
    assert ask["roles"] == {"ministry_leader_roles": ["Coordinator"]}
    assert "Example" not in database.asked[0]["asks"]


@pytest.mark.parametrize(
    "current",
    [
        None,
        campaign("archived"),
        campaign(modules=["census"]),
        campaign(ministry_duids=[]),
    ],
    ids=["none", "archived", "no module", "no Ministries"],
)
def test_nothing_is_read_when_nobody_is_missing(database, current):
    """No fact, line or query between campaigns, or without Ministries."""
    assert home_leader_counts(current, NOW) == (0, 0)
    assert database.statements == []


@pytest.mark.parametrize("state", ["draft", "scheduled", "active", "closed"])
def test_the_leader_roles_nobody_holds_are_named(database, state):
    """Leaders to add asks this in any state (#3891), in one query."""
    database.answer = ('["Chairperson", "Staff"]', False)
    assert roles_nobody_holds(campaign(state)) == ["Chairperson", "Staff"]
    assert database.statements == ["SET LOCAL jit = off", counting.HELD_SQL]
    database.answer = ('["Chairperson", "Staff"]', True)
    assert roles_nobody_holds(campaign(state)) is None


@pytest.mark.parametrize("current", [None, campaign(modules=["census"])])
def test_no_role_is_named_without_a_campaign_that_asks_about_ministries(
    database, current
):
    """Setting a role in ParishSoft would not help there, and nothing is read."""
    assert roles_nobody_holds(current) is None
    assert database.statements == []
