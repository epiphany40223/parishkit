"""The Updates page's settings form (#3214): what applies, whose clock, the review,
and what the page says once it is saved. Pages and answers are
``updates_components``'."""

import json
import re

import pytest

from .review_helpers import answer_reviews
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_in_place import MARK, MARKED
from .updates_components import FORM, PAGE, REFUSED, REVIEW, STATUS
from .waits import (
    available,
    eventually,
    greyed,
    has_attribute,
    has_text,
    has_value,
    hidden,
    same_place,
    styled,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
SAVE_HINT = "Change a setting to save it."
HINT = "#updates-form-unchanged-hint"
OUTCOME = "#updates-outcome"
# Where each control and line of the form sits on the page.
PLACES = """() => [...document.querySelectorAll(
  '#updates-form :is(input:not([type=hidden]), select, button, h2), #updates-outcome')]
  .flatMap((node) => {
    const box = node.getBoundingClientRect();
    return [box.left + scrollX, box.top + scrollY];
  })"""


def gate(page, enabled):
    """Save is available, or waits for a change and says so."""
    from playwright.sync_api import expect

    button = page.get_by_role("button", name="Save", exact=True)
    line = page.locator(HINT)
    expect(line).to_have_text(SAVE_HINT)
    if enabled:
        expect(button).to_be_enabled()
        expect(line).to_have_css("visibility", "hidden")
    else:
        expect(button).to_be_disabled()
        expect(line).to_have_css("visibility", "visible")


def fields(page):
    """The form's fields after the two switches."""
    form = page.locator("#updates-form")
    return {
        name: form.locator(f'[name="{name}"]')
        for name in (
            "cadence",
            "weekday",
            "start",
            "end",
            "deferral_days",
            "campaign_hold",
        )
    }


def test_what_does_not_apply_stays_in_its_place_and_says_why(page, component_origin):
    """Turning a switch off greys what it governs, the inner switch's own group
    stays greyed when the outer one comes back, and nothing moves."""
    open_page(page, component_origin, FORM, width=1280)
    styled(page)
    parts = fields(page)
    check = page.get_by_label("Check for new releases")
    install = page.get_by_label("Install updates automatically")
    why = page.locator("#updates-why")
    places = page.evaluate(PLACES)
    # Once a day needs no day of the week.
    greyed(parts["weekday"])
    parts["cadence"].select_option("weekly")
    available(parts["weekday"])
    parts["cadence"].select_option("daily")
    install.uncheck()
    for part in parts.values():
        greyed(part)
    has_text(why, re.compile("“Install updates automatically” is on"))
    check.uncheck()
    greyed(install)
    assert "updates-why" in install.get_attribute("aria-describedby").split()
    has_text(why, re.compile("“Check for new releases” is on"))
    assert "Install updates" not in why.inner_text()
    gate(page, True)
    assert same_place(page.evaluate(PLACES), places)
    check.check()
    available(install)
    greyed(parts["start"])
    install.check()
    available(parts["start"])
    greyed(parts["weekday"])
    gate(page, False)
    assert same_place(page.evaluate(PLACES), places)


@pytest.mark.parametrize(
    ("zone", "name", "start", "end", "day", "line"),
    [
        ("America/New_York", "form", "02:00", "05:00", "", "2:00 AM to 5:00 AM"),
        ("America/Los_Angeles", "form-weekly", "23:00", "02:00", "5", "the next day"),
        ("Asia/Kolkata", "form-weekly", "11:30", "14:30", "6", "11:30 AM to 2:30 PM"),
    ],
)
def test_the_saved_hours_are_shown_in_the_readers_zone(
    browser_engine, component_origin, zone, name, start, end, day, line
):
    """Filled in without counting as a change; another zone than the saved one is
    named."""
    context = browser_engine.new_context(timezone_id=zone)
    try:
        page = context.new_page()
        problems = open_page(page, component_origin, PAGE + name, width=1280)
        parts = fields(page)
        has_value(parts["start"], start)
        has_value(parts["end"], end)
        has_value(parts["weekday"], day)
        window = page.locator("[data-updates-window]")
        has_text(window, re.compile(f"{line}.*, 3 hours"))
        note = page.locator("[data-link-zone]")
        if zone == "America/New_York":
            hidden(note)
        else:
            has_text(note, re.compile("saved in the time zone America/New_York"))
        # An engine may give a zone's older name (Asia/Calcutta).
        here = page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
        has_value(page.locator('#updates-form [name="zone"]'), here)
        gate(page, False)
        assert problems == []
    finally:
        context.close()


def test_the_window_says_its_length_and_refuses_less_than_an_hour(
    page, component_origin
):
    open_page(page, component_origin, FORM, width=1280)
    styled(page)
    parts, line = fields(page), page.locator("[data-updates-window]")
    places = page.evaluate(PLACES)
    parts["start"].fill("2am")
    for end, words in (
        ("3:00", "2:00 AM to 3:00 AM, 1 hour."),
        ("4:30am", "2:00 AM to 4:30 AM, 2 h 30 min."),
        ("1am", "2:00 AM to 1:00 AM the next day, 23 hours."),
        ("2am", "Any time of day."),
    ):
        parts["end"].fill(end)
        has_text(line, words)
        gate(page, True)
    parts["end"].fill("2:59")
    has_text(line, re.compile("at least an hour"))
    save = page.get_by_role("button", name="Save", exact=True)
    greyed(save)
    has_text(page.locator("#updates-complete-hint"), re.compile("at least an hour"))
    # To is the field in error, and the line describes it, also once left.
    parts["end"].press("Tab")
    page.wait_for_timeout(1500)
    greyed(save)
    has_attribute(parts["end"], "aria-invalid", "true")
    assert "updates-window" in parts["end"].get_attribute("aria-describedby").split()
    # An edit of the other time clears it too.
    parts["start"].fill("1am")
    has_attribute(parts["end"], "aria-invalid", "false")
    assert "updates-window" not in parts["end"].get_attribute("aria-describedby")
    gate(page, True)
    parts["start"].fill("2am")
    has_attribute(parts["end"], "aria-invalid", "true")
    greyed(save)
    parts["end"].fill("nonsense")
    has_text(line, "")
    greyed(save)
    # The saved hours as this browser's zone, Pacific, shows them.
    parts["start"].fill("11pm")
    parts["end"].fill("02:00")
    gate(page, False)
    assert same_place(page.evaluate(PLACES), places)


def test_a_change_is_reviewed_saved_and_not_called_used_yet(page, component_origin):
    """Save lists the changes and their warning; Apply redraws the form and says
    no more than that it is saved, while the status reads itself again."""
    reviews = answer_reviews(page, component_origin, REVIEW, address=FORM)
    reads = []
    page.on("request", lambda r: STATUS in r.url and reads.append(r.url))
    problems = open_page(page, component_origin, FORM, width=1280)
    page.evaluate(MARK)
    parts = fields(page)
    parts["start"].fill("10pm")
    parts["deferral_days"].fill("0")
    page.get_by_role("button", name="Save", exact=True).click()
    dialog = page.get_by_role("dialog", name="Save the update settings?")
    visible(dialog)
    lines = dialog.locator("#updates-review-summary li")
    assert lines.count() == 2
    assert "2 days" in lines.nth(1).inner_text()
    assert (
        "on the day it is published" in dialog.locator(".notice-warning").inner_text()
    )
    # The warning is heard with the dialog's question.
    described = dialog.get_attribute("aria-describedby").split()
    assert described == ["updates-review-summary", "updates-review-warnings"]
    assert dialog.locator("#updates-review-warnings .notice-warning").count() == 1
    assert "reviewed=mark" in reviews[0] and "start=22%3A00" in reviews[0]
    dialog.get_by_role("button", name="Apply").click()
    hidden(dialog)
    has_text(page.locator(OUTCOME), re.compile("Settings saved. The top of the page"))
    has_attribute(page.locator('#updates-form [name="reviewed"]'), "value", "mark2")
    # The redrawn form has its hours in the reader's zone, and its line.
    has_text(page.locator("[data-updates-window]"), re.compile("7 hours"))
    gate(page, False)
    eventually(page, "document.getElementById('updates-status') !== null")
    for _ in range(50):
        if reads:
            break
        page.wait_for_timeout(100)
    assert reads, "the status was not read again after the save"
    assert page.evaluate(MARKED) == "kept" and problems == []


def test_a_refused_value_is_marked_at_its_field(page, component_origin):
    answer_reviews(page, component_origin, REFUSED, 400, address=FORM)
    open_page(page, component_origin, FORM, width=1280)
    parts = fields(page)
    parts["deferral_days"].fill("4")
    page.get_by_role("button", name="Save", exact=True).click()
    has_attribute(parts["end"], "aria-invalid", "true")
    has_text(page.locator("#id_end_error"), re.compile("at least an hour"))
    assert not page.locator("#updates-review").is_visible()
    assert parts["deferral_days"].input_value() == "4"


def test_a_refused_save_is_explained_and_keeps_what_was_typed(page, component_origin):
    refusal = {
        "errors": [{"code": "stale_version"}],
        "refusal": {
            "message": "The update settings changed since you opened this page.",
            "fix": "Reload the page to see them, then make your change again.",
        },
    }

    def refuse(route):
        """Refuse the Review as a page out of date is."""
        if route.request.method != "POST":
            route.fallback()
            return
        route.fulfill(
            status=409, content_type="application/json", body=json.dumps(refusal)
        )

    page.route(lambda url: url == component_origin + FORM, refuse)
    open_page(page, component_origin, FORM, width=1280)
    parts = fields(page)
    parts["start"].fill("12:30 am")
    page.get_by_role("button", name="Save", exact=True).click()
    error = page.locator("#updates-review [data-confirm-error]")
    has_text(error, re.compile("changed since you opened.*Reload the page", re.S))
    page.get_by_role("button", name="Cancel").click()
    # As the time box writes what was typed, once left.
    assert parts["start"].input_value() == "00:30"


def test_a_poll_leaves_the_form_alone(page, component_origin):
    """The page reads its status again while somebody types (UI-R-012)."""
    from .updates_components import NOW

    page.clock.install(time=NOW)
    open_page(page, component_origin, FORM, width=1280)
    box = fields(page)["deferral_days"]
    box.fill("7")
    page.clock.run_for(31_000)
    has_text(page.locator(".updates-note"), re.compile("An update did not finish"))
    assert box.input_value() == "7"
    assert page.evaluate("document.activeElement.name") == "deferral_days"


def test_without_saved_settings_the_form_can_be_saved_as_it_is(page, component_origin):
    open_page(page, component_origin, PAGE + "form-first", width=1280)
    has_value(fields(page)["start"], "02:00")
    available(page.get_by_role("button", name="Save", exact=True))


@pytest.mark.parametrize("name", ["on-unready", "attention", "missing"])
def test_where_it_can_not_be_saved_there_is_no_form(page, component_origin, name):
    """And one place says why: the state line, unless it says that all is well."""
    open_page(page, component_origin, PAGE + name, width=1280)
    assert page.locator("#updates-form").count() == 0
    assert page.locator("#updates-no-form").count() == (name == "on-unready")


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("name", ["form-weekly", "form-reporting", "form-first"])
def test_the_form_fits_a_phone_and_passes_axe(
    page, component_origin, axe_source, name, scheme
):
    problems = open_page(page, component_origin, PAGE + name, width=320, scheme=scheme)
    styled(page)
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
    assert axe_violations(page, axe_source) == [] and problems == []
