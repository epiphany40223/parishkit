"""Last year's mail schedules and report emails (#527), without a database.

How each keeps its distance from the campaign's start, and what isn't offered and why.
The page and its save are in ``database/test_campaign_create_from_file_postgresql.py``.
"""

from datetime import UTC, date, datetime, timedelta

import pytest

from parishkit.stewardship.accounts import campaign_setup_mailings as last_year
from parishkit.stewardship.accounts import schedule_suggestions, suggested_reports
from parishkit.stewardship.accounts.campaign_setup_reader import (
    SetupFileRefused,
    mailings,
)
from parishkit.stewardship.campaigns.report_presets import DAILY, WEEKLY
from parishkit.stewardship.reports.charts import CHARTS
from parishkit.stewardship.reports.report_email_changes import EDITABLE, change_rows

from .browser.campaign_setup_upload_components import example, packed
from .campaign_factory import campaign
from .content_factory import content

OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2055, 6, 1, tzinfo=UTC)
EMAILS = {
    "email.initial.1": content(OWNER, kind="email", slot="initial"),
    "email.reminder.1": content(OWNER, kind="email", slot="reminder"),
    "email.reminder.2": content(OWNER, kind="email", slot="reminder"),
}
RECORDS = [*EMAILS.values()]


def values(start="2055-09-30", end="2055-10-30"):
    """This year's campaign: as many days as last year's, unless told otherwise."""
    return campaign(start_date=start, end_date=end)["values"]


def last(change=None, gone=()):
    """The example's mailings after ``change(document)``, without the ``gone`` texts."""
    document = example()
    if change is not None:
        change(document)
    emails = {key: row["id"] for key, row in EMAILS.items() if key not in gone}
    return last_year.LastYear(mailings(packed(document)), emails)


def offered(found, this=None, now=NOW):
    """The schedules' kinds, dates and times, and what is said of the others."""
    entries, left = last_year.schedules(found, this or values(), now)
    if entries is not None:
        entries = [(row["kind"], row["date"], row["time"]) for row in entries]
    return entries, {line.label: line.words for line in left}


def report(found, number=1, this=None, now=NOW):
    """A report's moved schedule, or None, and what is said of those not offered."""
    kept, left = last_year.reports(found, this or values(), OWNER, now)
    row = kept.get(f"last_{number}")
    return row and row["schedule"], {line.label: line.words for line in left}


def test_schedules_keep_their_distance_from_the_start():
    """Last year began on October 1, with reminders 9 and 19 days later."""
    assert offered(last()) == (
        [
            ("initial", "2055-09-30", "09:00"),
            ("reminder", "2055-10-09", "09:00"),
            ("reminder", "2055-10-19", "09:00"),
        ],
        {},
    )
    entries, _left = last_year.schedules(last(), values(), NOW)
    assert [row["template_version"] for row in entries] == [
        row["id"] for row in EMAILS.values()
    ]
    # They follow a start that is changed on Campaign settings.
    later = offered(last(), values("2055-10-07", "2055-11-06"))[0]
    assert [day for _kind, day, _time in later] == [
        "2055-10-07",
        "2055-10-16",
        "2055-10-26",
    ]


def test_a_leap_day_counts_as_a_day():
    """Days are counted, so February 29 in either year moves nothing by itself."""

    def in_spring(document):
        """Last year's campaign over a February 29, with a reminder on it."""
        document["campaign"] |= {"start_date": "2056-02-20", "end_date": "2056-03-20"}
        for row, day in zip(
            document["schedules"],
            ("2056-02-20", "2056-02-29", "2056-03-01"),
            strict=True,
        ):
            row["date"] = day

    this = values("2057-02-18", "2057-03-18")
    assert [day for _kind, day, _time in offered(last(in_spring), this)[0]] == [
        "2057-02-18",
        "2057-02-27",
        "2057-02-28",
    ]


def test_a_file_of_two_years_ago():
    """The distance counts, not the year."""
    entries, left = offered(last(), values("2056-10-04", "2056-11-04"))
    assert entries[0] == ("initial", "2056-10-04", "09:00") and not left
    assert entries[2] == ("reminder", "2056-10-23", "09:00")


def test_a_reminder_that_does_not_fit_is_named():
    """A shorter campaign: the second reminder falls after its end."""
    entries, left = offered(last(), values(end="2055-10-15"))
    assert [kind for kind, _day, _time in entries] == ["initial", "reminder"]
    assert left == {
        "Reminder that would be sent on October 19, 2055": (
            "It falls outside this campaign's dates.",
        )
    }


def test_an_email_that_is_gone_is_named():
    """Its schedule has nothing to send; the others stay."""
    entries, left = offered(last(gone=["email.reminder.1"]))
    assert [day for _kind, day, _time in entries] == ["2055-09-30", "2055-10-19"]
    assert left == {
        "Reminder that would be sent on October 9, 2055": ("Its email isn't there.",)
    }


def test_the_rules_between_schedules():
    """An edited file: two invitations, a reminder before them and two at one time."""

    def crowded(document):
        """Last year's three schedules and three that break a rule."""
        first, second, _third = document["schedules"]
        first["date"] = "2054-10-02"
        document["schedules"] += [
            first | {"date": "2054-10-05"},
            second | {"date": "2054-10-01"},
            second | {"text": "email.reminder.2"},
        ]

    entries, left = offered(last(crowded))
    assert [day for _kind, day, _time in entries] == [
        "2055-10-01",
        "2055-10-09",
        "2055-10-19",
    ]
    assert left == {
        "Invitation that would be sent on October 4, 2055": (
            "A campaign has one invitation.",
        ),
        "Reminder that would be sent on September 30, 2055": (
            "It isn't after the invitation.",
        ),
        "Reminder that would be sent on October 9, 2055": (
            "Another reminder is sent at the same time.",
        ),
    }


def test_no_more_is_suggested_than_one_save_can_hold():
    """The earliest come, with room for every report email; the others are named."""

    def many(document):
        """Ninety reminders, a minute apart."""
        first, second, _third = document["schedules"]
        document["schedules"] = [first] + [
            second | {"time": f"{10 + number // 60}:{number % 60:02}:00"}
            for number in range(90)
        ]

    entries, left = last_year.schedules(last(many), values(), NOW)
    assert len(entries) == last_year.SCHEDULE_LIMIT == 80
    assert [entries[0]["kind"], entries[-1]["time"]] == ["initial", "11:18"]
    assert len(left) == 11
    assert {line.words for line in left} == {
        ("At most 80 schedules can be added at once.",)
    }


def test_the_usual_set_stands_in_for_an_invitation_that_is_gone():
    """Its email is gone, so last year's reminders have nothing to follow."""
    found = last(gone=["email.initial.1"])
    entries, left = offered(found)
    assert entries is None and len(left) == 3
    usual = schedule_suggestions.entries(values(), RECORDS, NOW, found)
    assert usual == schedule_suggestions.entries(values(), RECORDS, NOW)
    assert [row["date"] for row in usual] == ["2055-09-30", "2055-10-23"]


def test_nothing_is_suggested_once_the_invitation_has_passed():
    """Not the usual set either: that would send at another time than was shown."""

    def early(document):
        """Last year's invitation went out at 7 in the morning."""
        document["schedules"][0]["time"] = "07:00:00"

    # 7:30 and 9:00 AM Eastern daylight time on the first day.
    at = datetime(2055, 9, 30, 11, 30, tzinfo=UTC)
    assert schedule_suggestions.entries(values(), RECORDS, at)
    assert schedule_suggestions.entries(values(), RECORDS, at, last(early)) == []
    assert schedule_suggestions.entries(values(), RECORDS, at, last())


def test_a_file_without_schedules_has_the_usual_set():
    """And nothing to say about it."""
    found = last(lambda document: document.update(schedules=[]))
    assert offered(found) == (None, {})


def test_every_row_has_an_id_of_its_own():
    """Two reminders are two rows."""
    names = {row["id"]: row["id"] for row in RECORDS}
    rows = schedule_suggestions.rows(values(), RECORDS, OWNER, NOW, names, last())
    assert len({row.id for row in rows}) == 3
    assert {row.status_label for row in rows} == {"Not saved yet"}


def test_reports_come_with_groups_and_without_skips():
    """A one-time send moves; the campaign's own bounds follow it by themselves."""
    kept, left = last_year.reports(last(), values(), OWNER, NOW)
    council, weekly = kept["last_1"], kept["last_2"]
    assert not left
    assert council["schedule"] == {
        "type": "once",
        "date": "2055-10-14",
        "time": "07:00:00",
    }
    assert council["recipients"] == [{"group": "administrators"}]
    assert council["intro_html"] == "<p>For the council.</p>"
    assert weekly["recipients"] == [{"group": "staff"}]
    assert weekly["schedule"]["from"] == "campaign_start"
    assert all(row["skip_dates"] == row["paused_ranges"] == [] for row in kept.values())


def test_a_repeat_with_dates_of_its_own_moves_too():
    """Both of its calendar days keep their distance."""

    def dated(document):
        """From October 5 until November 9."""
        document["reports"][1]["schedule"] |= {
            "from": "2054-10-05",
            "until": "2054-11-09",
        }

    moved, left = report(last(dated), 2)
    assert (moved["from"], moved["until"]) == ("2055-10-04", "2055-11-08") and not left


def test_a_report_that_can_send_no_more_is_named():
    """Its one send has passed; the other report stays, under its own key."""
    after = datetime(2055, 10, 15, tzinfo=UTC)
    moved, left = report(last(), now=after)
    assert moved is None
    assert left == {
        "Report email: Council report": ("Its last send would be in the past.",)
    }
    assert report(last(), 2, now=after)[0] is not None


def test_a_gone_block_is_named_and_the_report_stays():
    """The block of another version too (the reader's rule)."""

    def outdated(document):
        """One block that no release has and one of another version."""
        blocks = document["reports"][1]["blocks"]
        blocks += [
            {"block": "horoscope", "version": 1, "options": {}},
            {"block": "campaign_totals", "version": 99, "options": {}},
        ]

    found = last(outdated)
    kept, _left = last_year.reports(found, values(), OWNER, NOW)
    assert [row["block"] for row in kept["last_2"]["blocks"]] == ["response_funnel"]
    named = last_year.not_offered(found, values(), OWNER, NOW)
    assert [(row.label, [*row.names]) for row in named] == [
        (
            "Report email: Weekly report",
            [
                "Its part “horoscope” is left out: this release can't use it.",
                "Its part “Campaign totals” is left out: this release can't use it.",
            ],
        )
    ]


def with_charts(*charts, others=()):
    """The example whose Weekly report chose these charts, beside ``others``."""

    def change(document):
        """Its blocks, the charts first."""
        document["reports"][1]["blocks"] = [
            {
                "block": "participation_charts",
                "version": 1,
                "options": {"charts": [*charts]},
            },
            *others,
        ]

    return last(change)


FUNNEL = {"block": "response_funnel", "version": 1, "options": {}}
PLEDGES_GONE = (
    "Its chart “Effective annual pledges” is left out: it needs Financial stewardship."
)


@pytest.mark.parametrize(
    ("chosen", "others", "blocks", "said"),
    [
        (
            ["first_submissions", "pledges"],
            [],
            [("participation_charts", {"charts": ["first_submissions"]})],
            PLEDGES_GONE,
        ),
        # Every chart that this campaign has is no choice, as the editor stores it.
        ([*CHARTS], [], [("participation_charts", {})], PLEDGES_GONE),
        (["pledges"], [FUNNEL], [("response_funnel", {})], PLEDGES_GONE),
        (["pledges"], [], None, "All it shows needs Financial stewardship."),
        (
            ["first_submissions"],
            [],
            [("participation_charts", {"charts": ["first_submissions"]})],
            None,
        ),
    ],
)
def test_a_chart_that_this_campaign_lacks_is_named(chosen, others, blocks, said):
    """The save would refuse all of the suggestions because of it."""
    census = values() | {"modules": ["census"], "financial": None}
    found = with_charts(*chosen, others=others)
    kept, left = last_year.reports(found, census, OWNER, NOW)
    weekly = kept.get("last_2")
    drawn = weekly and [(one["block"], one["options"]) for one in weekly["blocks"]]
    assert drawn == blocks
    assert {line.label: line.words for line in left} == (
        {"Report email: Weekly report": (said,)} if said else {}
    )
    # What is offered can be saved.
    rows = [
        {"operation": "create", "values": {key: row[key] for key in EDITABLE}}
        for row in kept.values()
    ]
    patch, _due, _changes = change_rows(rows, {}, census, NOW, campaign_id=OWNER)
    assert len(patch) == len(kept)


def test_a_report_whose_name_is_taken_is_named():
    """Until the suggestions are added: then it may be the one that was."""
    after = datetime(2055, 10, 15, tzinfo=UTC)
    saved = ["council  REPORT", "weekly report"]
    named = last_year.not_offered(last(), values(), OWNER, after, saved)
    assert [(row.label, [*row.names]) for row in named] == [
        (label, ["This campaign already has a report email with this name."])
        for label in ("Report email: Council report", "Report email: Weekly report")
    ]
    assert not last_year.not_offered(last(), values(), OWNER, after, saved, added=True)


def test_without_last_years_dates_only_bound_reports_come():
    """Dates that today's rules refuse: nothing can be counted from them."""

    def backwards(document):
        """A campaign that ends before it starts."""
        document["campaign"]["end_date"] = "2054-09-01"

    found = last(backwards)
    assert found.mailings.start_date is None
    assert offered(found) == (None, {})
    kept, left = last_year.reports(found, values(), OWNER, NOW)
    assert list(kept) == ["last_2"]
    assert left[0].words == ("Its dates don't fit this campaign.",)


def test_a_day_that_no_calendar_has_is_last_years():
    """Its line names the day in the file."""

    def far(document):
        """A campaign at the end of the calendar."""
        document["campaign"] |= {"start_date": "2054-10-01", "end_date": "9999-12-30"}
        document["schedules"][2]["date"] = "9999-12-30"

    left = offered(last(far))[1]
    assert "Last year's reminder of December 30, 9999" in left


def test_the_light_read_refuses_what_is_no_file():
    """As the whole reader does."""
    with pytest.raises(SetupFileRefused):
        mailings(b"{")


def form(data, found, saved=()):
    """The suggested report emails of a campaign from the file."""
    theirs, _left = last_year.reports(found, values(), OWNER, NOW)
    return suggested_reports.SuggestedReports(
        data,
        keys=suggested_reports.offered(saved, OWNER, theirs),
        campaign=values(),
        campaign_id=OWNER,
        now=NOW,
        last=theirs,
    )


def test_last_years_reports_take_the_place_of_the_usual_two():
    """Each is a tick with its time in words, and no field for it."""
    rows = suggested_reports.rows(form(None, last()))
    assert [row["name"] for row in rows] == ["Council report", "Weekly report"]
    assert [row["recipients"] for row in rows] == ["All Administrators", "All Staff"]
    assert not any(row["time"] for row in rows) and all(row["segments"] for row in rows)
    assert [row["once"] for row in rows] == [True, False]
    assert not any(row["late"] for row in rows)
    # A report that was added meanwhile isn't offered again, nor are the usual ones.
    assert form(None, last(), [{"name": "weekly REPORT"}]).keys == ["last_1"]
    none = last(lambda document: document.update(reports=[]))
    assert form(None, none).keys == [DAILY, WEEKLY]


def test_a_ticked_report_is_created_as_it_was():
    """The tick is all that is posted."""
    ticked = form({"report_last_1": "yes"}, last())
    assert ticked.is_valid(), ticked.errors
    (entry,) = ticked.entries()
    assert entry["operation"] == "create"
    assert entry["values"]["name"] == "Council report"
    assert entry["values"]["schedule"]["date"] == "2055-10-14"
    assert not {"skip_dates", "paused_ranges"} & entry["values"].keys()
    assert suggested_reports.fields(["last_1", DAILY]) == {
        "zone",
        "report_last_1",
        "report_daily",
        "report_daily_time",
    }


def test_a_report_after_the_campaign_says_so():
    """Ticking it is the consent to a send after the last day."""

    def late(document):
        """Both of them run past the end."""
        document["reports"][0]["schedule"]["date"] = "2054-11-05"
        document["reports"][1]["schedule"]["until"] = "day_after_campaign_end"
        document["reports"][1]["schedule"]["weekdays"] = [*range(7)]

    assert all(row["late"] for row in suggested_reports.rows(form(None, last(late))))


def test_the_dates_of_the_example_are_a_year_of_whole_weeks():
    """What the tests above count with."""
    assert date(2055, 9, 30) - date(2054, 10, 1) == timedelta(days=364)
