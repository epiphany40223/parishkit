"""The memberships that end and aren't on Memberships to renew (#4462).

Which count, why each has no row, and the words and columns of their file. That
the list and the file are together all that ParishSoft has is proved on real data
in database/test_unlisted_memberships_postgresql.py.
"""

import csv
import io
from dataclasses import replace
from datetime import UTC, date, datetime
from random import Random
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.reports import pdf_design, renewals
from parishkit.stewardship.reports import unlisted_memberships as unlisted
from parishkit.stewardship.reports.renewals import Reading
from parishkit.stewardship.web import dates

from .test_renewals import CONFIRMED, HERE, KEEP, made, response, roster

PERIOD = {
    "ministry_duids": [4, 5],
    "financial": {"commitment_period_start": "2027-01-01"},
}
KEY = ("11", "4")
NOTE = (7, *KEY)
WHEN = datetime(2026, 12, 30, 18, 58, tzinfo=UTC)


@pytest.fixture(autouse=True)
def settings_of_the_campaign(monkeypatch):
    """The campaign's start of the period and roles, read from plain values."""
    monkeypatch.setattr(
        unlisted,
        "commitment_start",
        lambda values: date(2027, 1, 1) if "financial" in values else None,
    )
    monkeypatch.setattr(
        unlisted, "inactive_keys", lambda values: frozenset({"former member"})
    )


def reading(**changes):
    """What the list read: a campaign with a period, and Family 7's answer."""
    values = {"snapshot": "now", "values": PERIOD, "day": date(2026, 9, 11)}
    return Reading(**values | {"answered": frozenset({7})} | changes)


@pytest.mark.parametrize(
    ("end", "counts"),
    [
        ("2026-09-11", True),
        ("2027-12-30", True),
        # The period's last day covers it, as it does for Renewed.
        ("2027-12-31", False),
        ("2028-06-30", False),
        (None, False),
    ],
)
def test_which_end_dates_count(end, counts):
    """Before the last day of the commitment period, never without a date."""
    found = unlisted.among([roster(end=end)], set(), reading())
    assert found.before == date(2027, 12, 31)
    assert (found.count, found.empty) == (int(counts), not counts)


def test_without_a_period_a_year_ahead_counts():
    """A campaign without pledges: a year from the day the data was read."""
    rows = [roster(end="2027-09-10"), roster(ministry="5", end="2027-09-11")]
    found = unlisted.among(rows, set(), reading(values={}))
    assert found.before == date(2027, 9, 11)
    assert set(found.held) == {KEY}


def test_no_parishsoft_data_finds_nothing():
    """Before the first load there is no date to name either."""
    found = unlisted.find([], Reading())
    assert (found.before, found.count) == (None, 0)
    assert unlisted.scope_words(found) == "No ParishSoft data has been loaded yet."


def test_two_roles_are_one_membership_that_ends_with_the_later():
    """As on the list: by the roles that count, and else by any."""
    rows = [
        roster(role="Lector", end="2027-01-31", startDate="2026-02-01"),
        roster(role="Cantor", end="2027-06-30", startDate="2026-01-01"),
        # A role that doesn't count lasts longer: the one that counts ends.
        roster(ministry="5", role="Former member", end=None),
        roster(ministry="5", role="Usher", end="2027-01-31"),
        # Only a role that doesn't count.
        roster(ministry="6", role="Former member", end="2027-01-31"),
    ]
    found = unlisted.among(rows, set(), reading())
    assert {key: held.end for key, held in found.held.items()} == {
        KEY: "2027-06-30",
        ("11", "5"): "2027-01-31",
        ("11", "6"): "2027-01-31",
    }
    assert found.starts == {KEY: "2026-01-01"}
    assert found.counting == {KEY, ("11", "5")}


def test_the_list_and_the_file_are_every_membership_that_ends():
    """Whatever the list has, the rest is found: none in both, none in neither."""
    random = Random(4462)
    for _ in range(200):
        rows = [
            roster(
                str(random.randrange(4)),
                str(random.randrange(4)),
                role=random.choice(["Lector", "Usher"]),
                end=random.choice([None, "2027-01-31", "2027-12-31"]),
                current=random.random() < 0.8,
            )
            for _ in range(random.randrange(12))
        ]
        keys = {(row["member_key"], row["ministry_key"]) for row in rows}
        ends = {
            key: [
                row["endDate"]
                for row in rows
                if (row["member_key"], row["ministry_key"]) == key
            ]
            for key in keys
        }
        early = {key for key, days in ends.items() if set(days) == {"2027-01-31"}}
        listed = {key for key in keys if random.random() < 0.5}
        found = set(unlisted.among(rows, listed, reading()).held)
        assert found | (listed & early) == early
        assert not found & listed


def leave(state, ministry=4):
    """A request to leave, as ``read_requests`` gives it."""
    request = SimpleNamespace(state=state, now=("leave", ministry))
    return {(7, "11"): (SimpleNamespace(request=request, version=1),)}


def join(version, *, ignored=False):
    """A request to join Choir, as ``read_requests`` gives it."""
    return {(7, "11"): (renewals.Join(version, 4, 4, ignored),)}


@pytest.mark.parametrize(
    ("why", "changes", "said"),
    [
        (unlisted.NOT_SHOWN, {}, {}),
        (unlisted.NOT_ANSWERED, {"answered": frozenset({8})}, {}),
        (unlisted.REPORTED, {"left_out": {NOTE: renewals.REPORTED}}, {}),
        # Another Family's report says nothing of this one, but the leave is the
        # Member's own.
        (unlisted.NOT_SHOWN, {"left_out": {(8, *KEY): renewals.REPORTED}}, {}),
        (unlisted.LEAVING, {"left_out": {NOTE: renewals.LEAVING}}, {}),
        (unlisted.LEAVING, {"left_out": {(8, *KEY): renewals.LEAVING}}, {}),
        # The Family asked to join again since.
        (
            unlisted.NOT_SHOWN,
            {"left_out": {NOTE: renewals.REJOINED}, "leaves": leave("confirmed")},
            {"end": "2026-12-31"},
        ),
        (unlisted.NOT_SHOWN, {"leaves": leave("accepted"), "joins": join(2)}, {}),
        (unlisted.LEAVING, {"leaves": leave("accepted"), "joins": join(1)}, {}),
        (
            unlisted.LEAVING,
            {"leaves": leave("accepted"), "joins": join(2, ignored=True)},
            {},
        ),
        # Confirmed: it holds if the membership ends before the period starts.
        (unlisted.LEAVING, {"leaves": leave("confirmed")}, {"end": "2026-12-31"}),
        (unlisted.NOT_SHOWN, {"leaves": leave("confirmed")}, {}),
        (unlisted.LEAVING, {"leaves": leave("accepted")}, {}),
        (unlisted.NOT_SHOWN, {"leaves": leave("open")}, {}),
        (unlisted.NOT_SHOWN, {"leaves": leave("ignored")}, {}),
        (unlisted.NOT_SHOWN, {"leaves": leave("accepted", 5)}, {}),
        (unlisted.NOT_ASKED, {"values": PERIOD | {"ministry_duids": [5]}}, {}),
        # A campaign without Ministries asks about none.
        (unlisted.NOT_ASKED, {"values": {"ministry_duids": None}}, {}),
        (unlisted.ROLE, {}, {"role": "Former member"}),
        (unlisted.OUTSIDE, {}, {"inside": False}),
        # What no answer can change comes first.
        (
            unlisted.OUTSIDE,
            {"answered": frozenset(), "left_out": {NOTE: renewals.LEAVING}},
            {"inside": False},
        ),
        (
            unlisted.ROLE,
            {"answered": frozenset()},
            {"role": "Former member"},
        ),
    ],
)
def test_why_a_membership_has_no_row(why, changes, said):
    """One reason of the few, the first that holds."""
    asked = reading(**changes)
    others = unlisted.among(
        [roster(role=said.get("role", "Lector"), end=said.get("end", "2027-01-31"))],
        set(),
        asked,
    )
    found = unlisted.reason(
        KEY, others, asked, family=7, inside=said.get("inside", True)
    )
    assert found == why and unlisted.REASONS[found]


@pytest.mark.parametrize(
    ("changes", "noted"),
    [
        ({}, {}),
        # The Family reported the Member gone, and Staff accepted that.
        ({"stays": False}, {NOTE: renewals.REPORTED}),
    ],
)
def test_the_list_notes_why_it_left_a_membership_out(monkeypatch, changes, noted):
    """``kept_rows`` says so by Family, Member and Ministry, and gives the same rows
    whether or not anyone asks."""
    if "stays" in changes:
        monkeypatch.setattr(renewals, "staying", lambda *_, **__: False)
        monkeypatch.setattr(renewals, "reported_members", lambda reports: {7: {"11"}})
    held = renewals.held([roster()], frozenset())
    # A Member whom the Family reported is no longer among its answers.
    given = (
        [[response({} if noted else KEEP)]],
        {("then", "configuration"): held},
        held,
        held,
        HERE,
        {},
    )
    left_out = {}
    rows = renewals.kept_rows(*given, left_out=left_out)
    assert left_out == noted and len(rows) == 1 - len(noted)
    assert renewals.kept_rows(*given) == rows


@pytest.mark.parametrize(
    ("end", "noted"),
    [("2026-12-31", {NOTE: renewals.LEAVING}), ("2027-01-31", {})],
)
def test_a_leave_of_a_member_who_moved_counts_until_they_are_back(end, noted):
    """Confirmed, and then the Member moved to Family 8. The membership ends
    before the period starts, or ParishSoft has it for the period again. Family
    7 has no row either way."""
    shown = renewals.held([roster()], frozenset())
    now = renewals.held([roster(end=end)], frozenset())
    later = replace(response({}, snapshot="later"), version=2)
    left_out = {}
    rows = renewals.kept_rows(
        [[response(KEEP), later]],
        {("then", "configuration"): shown, ("later", "configuration"): {}},
        now,
        now,
        {"11": {"family_key": "8", "active": True}},
        {(7, "11"): (made("confirmed", was_confirmed=True, **CONFIRMED),)},
        date(2027, 1, 1),
        left_out=left_out,
    )
    assert rows == [] and left_out == noted


def named(**changes):
    """One row of the file, as ``named_rows`` gives it."""
    return {
        "family_duid": 123456,
        "family_name": "Featherstonehaugh, Maximiliana and Christopher",
        "family_active": True,
        "member_duid": 654321,
        "member_name": "Featherstonehaugh, Maximiliana",
        "ministry_duid": 4,
        "ministry_name": "Choir",
        "reason": unlisted.NOT_ANSWERED,
        "roles": "Lector",
        "start_date": date(2026, 1, 1),
        "end_date": date(2027, 1, 31),
        **changes,
    }


def test_the_three_files_have_the_same_columns():
    """By the list's own code, with no hint of what to renew."""
    zone, table = ZoneInfo("America/Chicago"), unlisted.TABLE
    rows = [named(), named(start_date=None, reason=unlisted.OUTSIDE)]
    body = renewals.renewals_csv(rows, zone, table=table).decode("utf-8-sig")
    headings, first, second = csv.reader(io.StringIO(body))
    assert tuple(headings) == table.headings
    assert len(table.weights) == len(table.headings)
    line = dict(zip(headings, first, strict=True))
    assert line["Why it isn't on the list"] == (
        "The Family hasn't answered about Ministries"
    )
    assert line["End date in ParishSoft"] == "2027-01-31"
    assert line["Start date in ParishSoft"] == "2026-01-01"
    assert dict(zip(headings, second, strict=True))["Start date in ParishSoft"] == ""
    context = dict(parish="P", campaign="C", as_of=WHEN, table=table)
    others = unlisted.among([roster()], set(), reading())
    with dates.using("mdy_long"):
        words = unlisted.scope_words(others)
        book = load_workbook(
            io.BytesIO(renewals.renewals_xlsx(rows, zone, filters=words, **context))
        )
        assert (
            renewals.renewals_pdf(rows, zone, filters=words, **context)[:4] == b"%PDF"
        )
    sheet, information = book.worksheets
    assert sheet.title == table.title
    assert tuple(cell.value for cell in sheet[1]) == table.headings
    details = dict(information.iter_rows(values_only=True, max_col=2))
    assert details["Report"] == "Not on Memberships to renew"
    assert words in details.values()
    assert words.startswith("Memberships that end before ")


def test_the_pdf_breaks_no_value(monkeypatch):
    """Each DUID, date and long name is whole in one drawn line."""
    lines, draw = [], pdf_design.Canvas.text

    def keep(canvas, x, y, value, *args, **options):
        """Keep the string, then draw it."""
        lines.append(value)
        return draw(canvas, x, y, value, *args, **options)

    monkeypatch.setattr(pdf_design.Canvas, "text", keep)
    renewals.renewals_pdf(
        [named(end_date=date(2027, 9, 30))],
        ZoneInfo("America/Chicago"),
        parish="P",
        campaign="C",
        as_of=WHEN,
        filters="F",
        table=unlisted.TABLE,
    )
    for whole in (
        "123456",
        "654321",
        "Sep 30, 2027",
        "Jan 1, 2026",
        "Featherstonehaugh,",
    ):
        assert any(whole in line for line in lines), whole
