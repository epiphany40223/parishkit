"""Naming many leaders and seeing a slip, without a database (#4054).

The words of a save that changed the campaign's Ministries, the line that
counts the Ministries without a leader, and when New user's confirmation says
that an address leads nothing. The reads behind them, under the real web role,
are in ``database/test_many_leaders_postgresql.py``.
"""

import contextlib
from types import SimpleNamespace

import pytest
from django.db import DatabaseError
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import (
    configuration_request_reads,
    ministry_leaders,
    ministry_views,
    user_views,
)
from parishkit.stewardship.accounts.campaign_preview import ministries_words
from parishkit.stewardship.accounts.ministry_leaders import (
    LeaderList,
    LeaderListRefused,
)


@pytest.mark.parametrize(
    ("removed", "added", "words"),
    [
        ([], [], None),
        (["Ushers", "choir"], [], "removed: choir, Ushers. Ministries added: none."),
        ([], ["Choir"], "removed: none. Ministries added: Choir."),
        (list("edcba"), ["Z"], "removed: a, b, c, d, e. Ministries added: Z."),
        (list("gfedcba"), [], "removed: a, b, c, d, e and 2 more. Ministries added"),
    ],
    ids=["nothing", "removed", "added", "five", "seven"],
)
def test_a_saved_change_names_what_left_and_what_came(removed, added, words):
    """In name order, up to five names; nothing at all when nothing changed."""
    found = ministries_words(removed, added)
    if words is None:
        assert found is None
    else:
        assert found.startswith(f"Ministries {words}")


def test_a_change_still_being_applied_names_nothing(monkeypatch):
    """No list is read before the change is in effect."""
    monkeypatch.setattr(
        configuration_request_reads, "_ministry_lists", lambda _id: pytest.fail("read")
    )
    status = SimpleNamespace(state="validating", request_id="x")
    assert configuration_request_reads.ministries_line(status) is None


@pytest.mark.parametrize("error", [DatabaseError("down"), KeyError("sections")])
def test_names_that_cannot_be_read_are_left_out(monkeypatch, error):
    """They only inform, so the applied change is still answered."""

    def failing(_id):
        """The failing read."""
        raise error

    monkeypatch.setattr(
        configuration_request_reads,
        "transaction",
        SimpleNamespace(atomic=contextlib.nullcontext),
    )
    monkeypatch.setattr(configuration_request_reads, "_ministry_lists", failing)
    status = SimpleNamespace(state="applied", request_id="x")
    assert configuration_request_reads.ministries_line(status) is None


def test_the_names_are_escaped_and_only_an_applied_change_shows_them():
    """A ParishSoft name is text, never markup."""

    def drawn(state, ministries):
        """Change status in ``state`` with this sentence."""
        return render_to_string(
            "stewardship/configuration-request-status.html",
            {
                "receipt": {"request_id": "x", "state": state},
                "ministries": ministries,
            },
        )

    words = ministries_words(["<b>Choir</b>"], [])
    text = drawn("applied", words)
    assert "<p data-change-ministries>" in text
    assert "&lt;b&gt;Choir&lt;/b&gt;" in text and "<b>" not in text
    assert "data-change-ministries>" not in drawn("applied", None)
    assert "data-change-ministries>" not in drawn("validating", words)


def coverage(led, monkeypatch, parameters=None):
    """Leaders by Ministry drawn by the view's own context, for Ministries 1 to
    ``len(led)``, each led or not."""
    leaders = [
        {"email": "a@example.org", "name": "Ann", "member_duid": 1, "ministries": duids}
        for duids in [[duid for duid, has in enumerate(led, 1) if has]]
        if duids
    ]
    monkeypatch.setattr(
        ministry_leaders,
        "ministry_names",
        lambda duids: {duid: f"M{duid}" for duid in duids},
    )
    monkeypatch.setattr(
        ministry_views, "read_leader_list", lambda _key: LeaderList(leaders, [])
    )
    context = ministry_views._leaders_context(
        SimpleNamespace(session=SimpleNamespace(session_key="key")),
        "by-ministry",
        parameters or {},
        [
            {"duid": duid, "name": f"M{duid:03}", "included": True}
            for duid in range(1, len(led) + 1)
        ],
        {"modules": ["ministry"]},
        ([], []),
    )
    return context, render_to_string("stewardship/ministries-by-ministry.html", context)


def test_the_line_counts_the_rows_without_a_leader_on_every_page(monkeypatch):
    """It matches the rows' own words, also when they take several pages."""
    context, text = coverage([True] + [False] * 60, monkeypatch)
    assert "Ministries without a leader in ParishSoft: 60 of 61." in text
    assert 0 < text.count("No leader in ParishSoft") < 60
    assert context["unled"] == 60


def test_the_line_says_when_none_is_left(monkeypatch):
    """Words, not a zero; a table with no Ministry has no line."""
    text = coverage([True, True], monkeypatch)[1]
    assert "Every Ministry here has a leader in ParishSoft." in text
    assert "without a leader" not in text
    assert 'id="ministry-coverage-unled"' not in coverage([], monkeypatch)[1]


def test_a_ministry_whose_leader_has_no_email_has_a_leader():
    """As its row, which says so in words of its own, and as Home counts it."""
    unreached = {"name": "W", "member_duid": 5, "ministries": [1], "no_email": True}
    [row] = ministry_leaders.ministry_rows(
        [{"duid": 1, "name": "Choir"}],
        [unreached | {"email": None, "user": False}],
    )
    assert row["leaders"] and "usable email" in str(row["note"])


CURRENT = "campaign"


def configuration(**values):
    """An applied configuration whose current campaign has these values."""
    rows = [{"id": CURRENT, "values": values}] if values else []
    return SimpleNamespace(
        current_campaign_id=CURRENT if values else None,
        active_configuration=SimpleNamespace(
            canonical_document={"sections": {"campaigns": rows}}
        ),
    )


@pytest.mark.parametrize(
    ("values", "data", "known"),
    [
        ({"modules": ["ministry"], "ministry_duids": [4]}, True, True),
        ({"modules": ["ministry"], "ministry_duids": [4]}, False, False),
        ({"modules": ["ministry"], "ministry_duids": []}, True, False),
        ({"modules": ["census"], "ministry_duids": []}, True, False),
        ({}, True, False),
    ],
    ids=["known", "no data", "no Ministries", "not asked", "no campaign"],
)
def test_who_leads_is_known_only_with_data_and_ministries(
    monkeypatch, values, data, known
):
    """Until then an address that leads nothing says nothing."""
    monkeypatch.setattr(
        user_views,
        "SourceCurrent",
        SimpleNamespace(objects=SimpleNamespace(first=lambda: None)),
    )
    monkeypatch.setattr(
        user_views, "current_catalog", lambda *_: object() if data else None
    )
    assert user_views._leaders_known(configuration(**values)) is known


def test_a_list_that_cannot_be_read_says_nothing(monkeypatch):
    """The note only informs, but a refused session is still refused."""
    request = SimpleNamespace(session=SimpleNamespace(session_key="key"))
    rows = [{"email": "ann@example.org"}]
    monkeypatch.setattr(
        user_views, "read_leader_list", lambda _key: LeaderList(rows, [])
    )
    assert user_views._leads_none(request, "ann@example.org") is False
    assert user_views._leads_none(request, "bo@example.org") is True

    def failing(error):
        """Have the read raise ``error``."""

        def read(_key):
            """The failing read."""
            raise error

        monkeypatch.setattr(user_views, "read_leader_list", read)

    failing(DatabaseError("down"))
    assert user_views._leads_none(request, "bo@example.org") is False
    failing(LeaderListRefused("refused"))
    with pytest.raises(LeaderListRefused):
        user_views._leads_none(request, "bo@example.org")
