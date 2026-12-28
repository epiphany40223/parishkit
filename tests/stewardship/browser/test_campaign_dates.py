"""Campaign form conveniences: period dates, a commitment period that may
overlap the campaign, and long selections."""

import pytest

from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def financial(page, component_origin):
    """Open Create the campaign with financial stewardship turned on."""
    page.goto(component_origin + "/campaign-create-long")
    page.get_by_label("Financial stewardship").check()
    return page.locator("form[data-campaign-form]")


def value(page, name):
    """The current value of a named form control."""
    return page.locator(f'[name="{name}"]').input_value()


def test_period_start_fills_an_empty_end_one_year_minus_a_day(page, component_origin):
    """Both periods fill an empty end; a typed end is never replaced."""
    financial(page, component_origin)
    page.locator('[name="financial_start"]').fill("2027-01-01")
    assert value(page, "financial_end") == "2027-12-31"
    visible(page.get_by_text("End date filled in; change it if needed."))
    # A filled-in end follows further edits of the start.
    page.locator('[name="financial_start"]').fill("2027-07-01")
    assert value(page, "financial_end") == "2028-06-30"
    # Leap day: the anniversary is Feb 28, so the period ends Feb 27.
    page.locator('[name="comparison_start"]').fill("2028-02-29")
    assert value(page, "comparison_end") == "2029-02-27"
    # An end the person entered stays.
    page.locator('[name="comparison_end"]').fill("2029-01-15")
    page.locator('[name="comparison_start"]').fill("2028-03-01")
    assert value(page, "comparison_end") == "2029-01-15"


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param("2027-01-01", "2027-12-31", id="before-the-campaign"),
        pytest.param("2027-01-15", "2028-01-14", id="during-it"),
        pytest.param("2027-02-07", "2028-02-06", id="on-its-last-day"),
        pytest.param("2027-02-08", "2028-02-07", id="after-it"),
    ],
)
def test_the_commitment_period_may_start_at_any_time(
    page, component_origin, start, end
):
    """For a campaign of 2027-01-05 to 2027-02-07 no commitment start is out
    of range (#3256), its end still follows one year on, and moving the
    campaign's dates afterwards marks nothing."""
    financial(page, component_origin)
    page.locator('[name="start_date"]').fill("2027-01-05")
    page.locator('[name="end_date"]').fill("2027-02-07")
    field = page.locator('[name="financial_start"]')
    field.fill(start)
    field.blur()
    assert field.get_attribute("min") is None
    assert field.evaluate("input => input.validity.valid")
    assert field.get_attribute("aria-invalid") != "true"
    assert value(page, "financial_end") == end
    assert page.locator('[name="financial_end"]').get_attribute("min") == end
    page.locator('[name="end_date"]').fill("2027-03-31")
    assert field.evaluate("input => input.validity.valid")
    assert page.locator("[data-overlap-confirmation]").count() == 0


def test_a_new_campaign_is_offered_the_next_calendar_year(page, component_origin):
    """Ticking Financial stewardship the first time fills both empty period
    starts with the server's suggestion (#3256) and their ends follow; an
    unticked campaign sends none, and a date the Administrator changes stays
    changed when the box is ticked again."""
    page.goto(component_origin + "/campaign-create-suggested")
    assert value(page, "financial_start") == value(page, "comparison_start") == ""
    posted = "form => [...new FormData(form).keys()]"
    form = page.locator("form[data-campaign-form]")
    assert "financial_start" not in form.evaluate(posted)
    box = page.get_by_label("Financial stewardship")
    box.check()
    shown = (
        "financial_start",
        "financial_end",
        "comparison_start",
        "comparison_end",
    )
    assert [value(page, name) for name in shown] == [
        "2027-01-01",
        "2027-12-31",
        "2026-01-01",
        "2026-12-31",
    ]
    for name in shown:
        field = page.locator(f'[name="{name}"]')
        assert field.evaluate("input => input.validity.valid"), name
    # The suggestion is only a start: a fiscal year takes its place.
    page.locator('[name="financial_start"]').fill("2027-07-01")
    assert value(page, "financial_end") == "2028-06-30"
    box.uncheck()
    assert "financial_start" not in form.evaluate(posted)
    box.check()
    assert value(page, "financial_start") == "2027-07-01"


PERIODS = ("financial_start", "financial_end", "comparison_start", "comparison_end")


def years(page):
    """The calendar years that the two periods hold, commitment first."""
    dates = [value(page, name) for name in PERIODS]
    assert [day[4:] for day in dates] == ["-01-01", "-12-31"] * 2
    assert dates[0][:4] == dates[1][:4] and dates[2][:4] == dates[3][:4]
    return int(dates[0][:4]), int(dates[2][:4])


@pytest.mark.parametrize(
    ("path", "today", "start", "year"),
    [
        pytest.param("-autumn", 2028, "2027-01-05", 2027, id="winter"),
        pytest.param("-autumn", 2028, "2027-03-31", 2027, id="last-day-of-march"),
        pytest.param("", 2027, "2027-04-01", 2028, id="first-day-of-april"),
        pytest.param("", 2027, "2027-10-03", 2028, id="autumn"),
    ],
)
def test_the_start_date_decides_the_suggested_year(
    page, component_origin, path, today, start, year
):
    """A campaign gets the periods of its start date (#4171), not those that
    the day it is set up suggests (``today``, always the other year here),
    whether the date is filled in before Financial stewardship is ticked or
    after it."""
    for first in (True, False):
        page.goto(component_origin + "/campaign-create-suggested" + path)
        if first:
            page.locator('[name="start_date"]').fill(start)
        page.get_by_label("Financial stewardship").check()
        if not first:
            assert years(page) == (today, today - 1)
            page.locator('[name="start_date"]').fill(start)
        assert years(page) == (year, year - 1)


def test_a_changed_period_no_longer_follows_the_start_date(page, component_origin):
    """What the person entered or cleared stays, also when it equals the
    suggestion; the other period still follows. A start date that is cleared
    or whose year is half typed changes nothing (#4171)."""
    page.goto(component_origin + "/campaign-create-suggested")
    page.get_by_label("Financial stewardship").check()
    start = page.locator('[name="start_date"]')
    start.fill("2027-10-03")
    assert years(page) == (2028, 2027)
    for unread in ("0002-01-05", ""):
        start.fill(unread)
        assert years(page) == (2028, 2027)
    commitment = page.locator('[name="financial_start"]')
    for entered in ("2027-07-01", "2028-01-01", ""):
        commitment.fill(entered)
        start.fill("2027-01-05")
        assert value(page, "financial_start") == entered
        assert value(page, "comparison_start") == "2026-01-01"
        start.fill("2027-10-03")
        assert value(page, "financial_start") == entered
        assert value(page, "comparison_start") == "2027-01-01"


def test_schedule_window_may_end_in_the_commitment_period(page, component_origin):
    """The schedules page bounds the campaign's end date by nothing: an end
    on or after its commitment period's start (2055-01-01) is not marked, and
    Review changes asks for its review (#3256)."""
    page.goto(component_origin + "/schedule-editor-financial")
    end = page.locator('[name="window-end_date"]')
    assert end.get_attribute("max") is None
    for day in ("2055-01-01", "2055-01-05", "2054-12-31"):
        end.fill(day)
        end.blur()
        assert end.evaluate("input => input.validity.valid")
        assert end.get_attribute("aria-invalid") != "true"
    # No emails are saved yet: say so instead of offering an empty list.
    visible(page.get_by_text("No invitation or reminder emails are saved yet"))
    assert page.get_by_role("link", name="Create the emails").get_attribute("href") == (
        "/admin/campaign/content/"
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_long_multi_selects_scroll_and_count_the_selection(
    page, component_origin, width
):
    """Hundreds of Ministries stay usable: a scroll bar, a count, no page scroll."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/campaign-create-long")
    page.get_by_label("Ministry stewardship").check()
    ministries = page.locator('select[name="ministry_duids"]')
    metrics = ministries.evaluate(
        """select => ({
            scroll: select.scrollHeight, client: select.clientHeight,
            overflow: getComputedStyle(select).overflowY,
        })"""
    )
    assert metrics["scroll"] > metrics["client"]
    assert metrics["overflow"] != "hidden"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    count = ministries.locator("xpath=following-sibling::p[@aria-live]")
    # A new campaign starts with every Ministry selected (data-new-campaign).
    assert count.inner_text() == "213 of 213 selected"
    ministries.select_option(["1", "5"])
    assert count.inner_text() == "2 of 213 selected"
    assert "Ctrl" in page.locator("#id_ministry_duids_helptext").inner_text()
