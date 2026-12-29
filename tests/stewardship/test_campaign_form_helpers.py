"""Campaign and schedule form helpers: period ends, the commitment period's
place around the campaign, saved emails."""

from datetime import date

import pytest

from parishkit.stewardship.accounts.campaign_forms import (
    CampaignForm,
    suggest_periods,
)
from parishkit.stewardship.campaigns.configuration import campaign_values

FINANCIAL = {
    "name": "Renewal",
    "timezone": "America/New_York",
    "start_date": "2054-10-01",
    "end_date": "2054-10-31",
    "financial_enabled": "on",
    "financial_start": "2055-01-01",
    "financial_end": "2055-12-31",
    "comparison_start": "2026-01-01",
    "comparison_end": "2026-12-31",
    "fund_duids": ["9"],
    "comparison_fund_duids": ["9"],
    "base_digest": "0" * 64,
}


def bound(**changes):
    """A bound campaign form with one fund in its catalog."""
    return CampaignForm(FINANCIAL | changes, funds=[("9", "Offertory")])


# A campaign in the first weeks of the calendar year it pledges for (#3256).
NEW_YEAR = {
    "start_date": "2027-01-05",
    "end_date": "2027-02-07",
    "financial_start": "2027-01-01",
    "financial_end": "2027-12-31",
}


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param(NEW_YEAR, id="starts-before-the-campaign"),
        pytest.param(
            NEW_YEAR | {"financial_start": "2027-01-15", "financial_end": "2028-01-14"},
            id="starts-during-the-campaign",
        ),
        pytest.param(
            NEW_YEAR | {"financial_start": "2027-02-07", "financial_end": "2028-02-06"},
            id="starts-on-the-last-day",
        ),
        pytest.param(
            NEW_YEAR | {"financial_start": "2027-02-08", "financial_end": "2028-02-07"},
            id="starts-after-the-campaign",
        ),
    ],
)
def test_the_commitment_period_may_start_before_during_or_after(changes):
    """No date of the campaign bounds the commitment period (#3256), on a new
    campaign or a saved one whose period moves, and the values it saves pass
    the whole campaign's own validation."""
    moved = {
        "modules": ["financial"],
        "end_date": "2027-02-07",
        "financial": {"start": "2027-02-08", "overlap_confirmed": False},
    }
    for previous in (None, moved):
        form = CampaignForm(
            FINANCIAL | changes, funds=[("9", "Offertory")], previous=previous
        )
        assert form.is_valid(), form.errors
        financial = form.values()["financial"]
        assert financial["start"] == changes["financial_start"]
        assert financial["overlap_confirmed"] is False
        assert campaign_values(form.values())


def test_an_overlapping_period_must_still_be_one_year():
    """The one-year rule stays, at the period's end."""
    form = bound(**NEW_YEAR | {"financial_end": "2028-02-07"})
    assert not form.is_valid()
    assert form.has_error("financial_end", "financial_period_length")


def test_the_retired_overlap_answer_is_kept_but_never_asked_for():
    """It is no field; a new period stores false and a saved answer stays."""
    assert "overlap_confirmed" not in bound().fields
    form = bound()
    assert form.is_valid(), form.errors
    assert form.values()["financial"]["overlap_confirmed"] is False
    kept = CampaignForm(
        FINANCIAL,
        funds=[("9", "Offertory")],
        previous={"modules": ["financial"], "financial": {"overlap_confirmed": True}},
    )
    assert kept.is_valid(), kept.errors
    assert kept.values()["financial"]["overlap_confirmed"] is True


def test_the_commitment_start_has_no_bound_in_the_browser():
    """The page script holds no commitment start: only the period's own end
    and the campaign's end name a start they must follow."""
    form = CampaignForm()
    html = str(form["financial_start"])
    assert "data-not-before" not in html and "data-missing-hint" not in html
    assert 'data-not-before="id_financial_start"' in str(form["financial_end"])
    assert 'data-not-before="id_start_date"' in str(form["end_date"])


@pytest.mark.parametrize(
    ("today", "year"),
    [
        (date(2026, 12, 28), 2027),
        (date(2027, 1, 2), 2027),
        (date(2027, 3, 31), 2027),
        (date(2027, 4, 1), 2028),
        (date(2027, 9, 15), 2028),
    ],
)
def test_a_new_campaign_is_offered_a_calendar_year(today, year):
    """Until there is a start date, today decides: January to March offer
    their own year (#4171). The suggestion (#3256) is an attribute, never a
    value: a campaign without Financial stewardship posts no period."""
    form = suggest_periods(CampaignForm(), today)
    start, comparison = (
        str(form[name]) for name in ("financial_start", "comparison_start")
    )
    assert f'data-suggested="{year}-01-01"' in start
    assert f'data-suggested="{year - 1}-01-01"' in comparison
    # The page script takes the start date's year instead once it has one.
    for html in (start, comparison):
        assert f'data-suggested-by="{form["start_date"].id_for_label}"' in html
    assert " value=" not in start + comparison
    # Campaign settings' saved campaign is offered nothing.
    assert "data-suggested" not in str(CampaignForm()["financial_start"])


def test_period_start_fields_name_the_end_they_fill():
    """The page script fills an empty end date from the start date."""
    form = CampaignForm()
    assert 'data-fills-end="financial_end"' in str(form["financial_start"])
    assert 'data-fills-end="comparison_end"' in str(form["comparison_start"])
    assert "Ctrl" in str(form.fields["fund_duids"].help_text)


def window(**data):
    """A schedules-page campaign window over a financial campaign."""
    from parishkit.stewardship.accounts.schedule_forms import ScheduleWindow

    from .campaign_factory import campaign, financial

    values = campaign(modules=["financial"], financial=financial())["values"]
    bound = {f"window-{name}": value for name, value in data.items()}
    return ScheduleWindow(
        bound or None, prefix="window", previous=values, editable=True
    )


def test_schedule_window_may_end_in_the_commitment_period():
    """The window's end may come before, on or after the fixed commitment
    period's start (2055-01-01, #3256)."""
    assert "overlap_confirmed" not in window().fields
    dates = {"timezone": "America/New_York", "start_date": "2054-10-01"}
    for end in ("2054-12-31", "2055-01-01", "2055-01-05"):
        form = window(**dates, end_date=end)
        assert form.is_valid(), form.errors
        assert form.values()["end_date"] == end
        assert form.values()["financial"]["start"] == "2055-01-01"


def test_schedules_without_a_saved_email_explain_what_to_do_first():
    """An empty template list is explained instead of offered."""
    from django.template.loader import render_to_string

    from parishkit.stewardship.accounts.schedule_forms import Schedules

    from .campaign_factory import campaign

    owner = campaign()
    schedules = Schedules(
        prefix="schedules",
        previous=[],
        templates=[],
        campaign_id=owner["id"],
        campaign=owner["values"],
    )
    assert not schedules.has_templates
    assert "No invitation" in str(
        schedules.forms[0].fields["template_version"].help_text
    )
    html = render_to_string(
        "stewardship/schedule-fields.html",
        {"schedules": schedules, "templates_url": "/admin/setup/content"},
    )
    assert "No invitation or reminder emails are saved yet." in html
    assert 'href="/admin/setup/content"' in html
