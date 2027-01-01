"""Choosing a calendar in a browser, and the picker's states under axe
(#2217), against a made-up module (``fake_module.planned.BUILDINGS``). No
service is asked: the test ends each lookup itself.

Sync UI spec, "Entity picker"; UI-R-010, UI-R-011, UI-R-013, UI-A-002,
UI-A-004.
"""

import time

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from parishkit.sync.modules import lookups, names, storage
from parishkit.sync.modules.names import Found
from parishkit.sync.secrets import slots

from ..test_modules_pickers import (  # noqa: F401
    HALL,
    LOADING,
    MODULE,
    PAGE,
    address,
    building,
    buildings,
    stored,
)
from ..test_modules_pickers import answer as end
from .conftest import ENGINES, STILL, axe_violations, description, visit
from .test_modules_browser import SCHEMES, WIDTHS

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

MAIN = "#f-main"
ROOMS = {
    f"c_{number:02d}{'a1b2c3d4' * 6}@group.calendar.example.org": Found(name)
    for number, name in enumerate(
        ["Chapel", "Church", "Kitchen", "Library", "Music Room", "Nursery"]
        + [f"Room {number}" for number in range(1, 9)]
    )
}
LISTED = {**ROOMS, HALL.id: Found("Parish Hall")}
CHOOSING = "Finish choosing first: Done or Cancel."


@pytest.fixture
def begun(monkeypatch):
    """Each lookup begun, never run by itself."""
    found = []
    monkeypatch.setattr(lookups, "begin", lambda *args: found.append(args))
    monkeypatch.setattr(lookups, "_threads", 0)
    monkeypatch.setattr(lookups, "THREADS", 99)  # none of them ever ends
    monkeypatch.setattr(lookups, "SOON", 0)
    return found


def answer(begun, number, *args, **more):
    """End the lookup of that number, once the server has begun it."""
    until = time.monotonic() + 5
    while len(begun) <= number and time.monotonic() < until:
        time.sleep(0.02)
    end(begun[number], *args, **more)


def opened(page, begun, field=MAIN, found=LISTED):
    """Open a field's picker, with its list in it."""
    number = len(begun)
    page.locator(f"{field}-change").click()
    answer(begun, number, found)
    expect(page.locator(f"{field}-count-outcome")).to_contain_text(
        f"{len(found)} calendars."
    )


def panel(page, field=MAIN):
    """A field's panel."""
    return page.locator(f"{field}-panel")


def test_one_is_chosen_from_the_list_and_saved(page, app, begun):
    """Done puts it in the field, Save keeps it, and its name stays."""
    record = building()
    visit(page, app.url(address(record)))
    page.locator(f"{MAIN}-change").click()
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
    expect(page.locator(f"{MAIN}-change")).to_have_attribute("aria-expanded", "true")
    expect(panel(page).locator("[data-picker-filter]")).to_be_focused()
    answer(begun, 0, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    expect(page.locator(f"{MAIN}-list-reads")).to_have_count(0)  # it stopped
    chosen = panel(page).get_by_role("radio", checked=True)
    expect(chosen).to_have_value(HALL.id)
    expect(chosen).to_be_in_viewport()
    panel(page).get_by_role("radio", name="Music Room").check()
    expect(page.locator(MAIN)).not_to_contain_text("Music Room")
    panel(page).get_by_role("button", name="Done").click()
    expect(panel(page)).to_be_hidden()
    expect(page.locator(f"{MAIN}-change")).to_be_focused()
    expect(page.locator(MAIN)).to_contain_text("Music Room")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    expect(page.locator(MAIN)).to_contain_text("Music Room")
    assert ROOMS[stored(record)["main"]].name == "Music Room"


def test_cancel_leaves_the_field_and_the_form_as_they_were(page, app, begun):
    """And the next time the panel opens with the field's own entry."""
    visit(page, app.url(address(building())))
    opened(page, begun)
    panel(page).get_by_role("radio", name="Nursery").check()
    panel(page).get_by_role("button", name="Cancel").click()
    expect(page.locator(f"{MAIN}-change")).to_be_focused()
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")
    page.locator(f"{MAIN}-change").click()  # its list is still held
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    expect(panel(page).get_by_role("radio", checked=True)).to_have_value(HALL.id)
    assert len(begun) == 1


def test_save_waits_for_the_panel_and_says_so(page, app, begun):
    """To whoever gets there by keyboard too: it keeps its place in the tab
    order, and the reason is its description. Enter in another field
    doesn't go around it."""
    record = building()
    visit(page, app.url(address(record)))
    page.locator("#f-note").fill("new words")
    assert description(page, "#cf-save") != [CHOOSING]
    opened(page, begun)
    assert description(page, "#cf-save") == [CHOOSING]
    page.locator("#cf-save").focus()
    expect(page.locator("#cf-save")).to_be_focused()
    page.keyboard.press("Enter")
    page.locator("#f-note").press("Enter")
    expect(page.locator("#cf-status-reason")).to_have_text(CHOOSING)
    expect(panel(page)).to_be_visible()
    assert stored(record)["note"] == ""
    panel(page).get_by_role("button", name="Cancel").click()
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    assert stored(record)["note"] == "new words"


def test_the_filter_narrows_the_list_by_keyboard(page, app, begun):
    """By name or ID; Enter does nothing, Down goes to the list, Escape
    shows all again."""
    record = building()
    before = storage.newest(MODULE).number
    visit(page, app.url(address(record)))
    opened(page, begun)
    box = panel(page).locator("[data-picker-filter]")
    box.fill("rOOm")
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("9 of 15 shown.")
    expect(panel(page).get_by_role("radio")).to_have_count(9)
    box.press("Enter")
    expect(panel(page)).to_be_visible()
    expect(box).to_be_focused()
    box.press("ArrowDown")
    expect(panel(page).get_by_role("radio", name="Music Room")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(panel(page).get_by_role("radio", name="Room 1")).to_be_checked()
    page.keyboard.press("Enter")
    expect(panel(page)).to_be_visible()
    box.fill("nowhere")
    expect(panel(page).locator("[data-picker-empty]")).to_have_text(
        "No calendars match “nowhere”."
    )
    box.press("Escape")
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    assert storage.newest(MODULE).number == before  # nothing was saved
    assert len(begun) == 1


def test_a_list_that_fails_can_be_asked_for_again(page, app, begun):
    """What was chosen stays, and the failure is told in Sync's words."""
    visit(page, app.url(address(building())))
    page.locator(f"{MAIN}-change").click()
    answer(begun, 0, words="Google refused it.")
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("Google refused it.")
    expect(page.locator(MAIN)).to_contain_text(HALL.id)
    panel(page).get_by_role("button", name="Try again").click()
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
    expect(panel(page).locator("[data-picker-filter]")).to_be_focused()
    answer(begun, 1, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    expect(panel(page).get_by_role("button", name="Try again")).to_be_hidden()


def test_one_that_isnt_listed_is_looked_up_by_its_id(page, app, begun):
    """Enter looks it up; Done with an ID not looked up says so and stays
    open, so it is never dropped without a word."""
    record = building()
    visit(page, app.url(address(record)))
    opened(page, begun)
    box = page.locator(f"{MAIN}-id")
    line = page.locator(f"{MAIN}-one-status-outcome")
    box.press("Enter")
    expect(line).to_have_text("Enter an ID first.")
    box.fill("visits@example.org")
    panel(page).get_by_role("button", name="Done").click()
    expect(line).to_have_text("Look this ID up first, or clear it.")
    expect(box).to_be_focused()
    box.press("Enter")
    expect(line).to_have_text("Asking Google Calendar…")
    answer(begun, 1, {}, gone={"visits@example.org"})
    expect(line).to_contain_text("shows no calendar with this ID")
    box.press("Enter")
    answer(begun, 2, {"visits@example.org": Found("Visits")})
    expect(line).to_have_text("Found and selected. Done keeps it.")
    expect(panel(page).get_by_role("radio", name="Visits")).to_be_checked()
    panel(page).get_by_role("button", name="Done").click()
    expect(page.locator(MAIN)).to_contain_text("Visits")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    assert stored(record)["main"] == "visits@example.org"
    page.locator(f"{MAIN}-change").click()  # its list is still held
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(
        "15 calendars. The one chosen now isn't on this list."
    )


def test_an_optional_one_can_be_taken_out(page, app, begun):
    """ "Not set" stands first, and not among what a filter found."""
    record = building(spare=HALL.id)
    visit(page, app.url(address(record)))
    opened(page, begun, "#f-spare")
    unset = panel(page, "#f-spare").get_by_role("radio", name="Not set")
    panel(page, "#f-spare").locator("[data-picker-filter]").fill("room")
    expect(unset).to_be_hidden()
    panel(page, "#f-spare").locator("[data-picker-filter]").fill("")
    unset.check()
    panel(page, "#f-spare").get_by_role("button", name="Done").click()
    expect(page.locator("#f-spare")).to_have_text("None chosen")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    assert stored(record)["spare"] is None


def test_one_panel_is_open_at_a_time(page, app, begun):
    """Opening another closes the first as Cancel does."""
    visit(page, app.url(address(building())))
    opened(page, begun)
    panel(page).get_by_role("radio", name="Nursery").check()
    page.locator("#f-spare-change").click()
    expect(panel(page)).to_be_hidden()
    expect(panel(page, "#f-spare")).to_be_visible()
    expect(page.locator("#f-spare-count-outcome")).to_have_text("15 calendars.")
    expect(page.locator(MAIN)).to_contain_text(HALL.id)
    assert description(page, "#cf-save") == [CHOOSING]


def test_an_added_item_has_a_picker_of_its_own(page, app, begun):
    """A copy of the blank one; its panel goes with its type or itself, and
    then Save waits no more."""
    record = building()
    visit(page, app.url(address(record)))
    page.get_by_role("button", name="Add place").click()
    field = "#f-places--n1--room--room"
    opened(page, begun, field)
    page.locator("#f-places--n1--type").select_option("other")
    expect(panel(page, field)).to_be_hidden()
    expect(page.locator("#cf-status-reason")).not_to_have_text(CHOOSING)
    page.locator("#f-places--n1--type").select_option("room")
    page.locator(f"{field}-change").click()
    expect(page.locator("#cf-status-reason")).to_have_text(CHOOSING)
    page.get_by_role("button", name="Remove place 1").click()
    expect(page.locator("#cf-status-reason")).not_to_have_text(CHOOSING)
    page.get_by_role("button", name="Add place").click()
    page.locator(f"{field}-change").click()
    panel(page, field).get_by_role("radio", name="Library").check()
    panel(page, field).get_by_role("button", name="Done").click()
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    (place,) = stored(record)["places"]
    assert ROOMS[place["room"]].name == "Library"


def test_choosing_clears_the_mark_and_warns_before_leaving(page, app, begun):
    """A refused form's entry goes with the mark, and a choice not saved is
    an edit like any other."""
    visit(page, app.url(f"{PAGE}buildings/new/"))
    page.locator("#cf-save").click()
    entry = page.locator('[data-error-for="f-main-change"]')
    expect(entry).to_be_visible()
    entry.click()
    expect(page.locator(f"{MAIN}-change")).to_be_focused()
    opened(page, begun)
    panel(page).get_by_role("radio", name="Kitchen").check()
    panel(page).get_by_role("button", name="Done").click()
    expect(page.locator(f"{MAIN}-error")).to_have_text("")
    expect(entry).to_be_hidden()
    page.get_by_role("link", name="Return to Buildings").click()
    expect(page.locator("#leave-dialog")).to_be_visible()


@pytest.mark.parametrize("width", WIDTHS)
def test_nothing_around_the_list_moves_as_it_comes(browser_engine, app, begun, width):
    """From loading to the list, a filter and a choice (UI-R-011), and the
    last row in view is cut, which shows that there are more."""
    context = browser_engine.new_context(
        viewport={"width": width, "height": 1000}, reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()

    def tops():
        """Where the list, the ID field and Done are."""
        page.evaluate(STILL)
        return page.evaluate(
            """(ids) => ids.map((each) => window.scrollY +
                document.querySelector(each).getBoundingClientRect().top)""",
            [f"{MAIN}-id", f"{MAIN}-panel [data-picker-done]"],
        )

    def cut():
        """How much of the last row in view shows."""
        return page.evaluate(
            """() => {
              const list = document.querySelector("#f-main-panel .picker-scroll");
              const end = list.getBoundingClientRect().bottom;
              const rows = Array.from(list.querySelectorAll("label"), (row) =>
                row.getBoundingClientRect());
              const last = rows.find((row) => row.top < end && row.bottom > end);
              return last ? (end - last.top) / last.height : 0;
            }"""
        )

    try:
        visit(page, app.url(address(building())))
        page.locator(f"{MAIN}-change").click()
        expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
        before = tops()
        answer(begun, 0, ROOMS)
        expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(
            "14 calendars. The one chosen now isn't on this list."
        )
        assert tops() == pytest.approx(before, abs=0.5)
        assert 0.2 < cut() < 0.8
        panel(page).locator("[data-picker-filter]").fill("kitchen")
        expect(page.locator(f"{MAIN}-count-outcome")).to_contain_text("1 of 14 shown.")
        assert tops() == pytest.approx(before, abs=0.5)
    finally:
        context.close()


STATES = ["closed", "unset", "missing", "loading", "list", "nomatch", "failed", "found"]


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", STATES)
def test_picker_states_have_no_axe_violations(
    browser_engine, app, axe_source, begun, state, width, scheme
):
    """Each state, at each width, in each scheme: no page scrolls sideways
    and every new control is a full-size target (UI-A-004)."""
    record = building()
    if state == "unset":
        slots.unbind(MODULE, "google", actor="admin@example.org")
    if state == "missing":
        names.saw("calendar", {}, asked=timezone.now(), complete=False, gone=[HALL.id])
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(address(record)))
        if state == "missing":
            expect(page.locator("[data-picker-missing]")).to_be_visible()
        if state == "loading":
            page.locator(f"{MAIN}-change").click()
            expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
        if state == "failed":
            page.locator(f"{MAIN}-change").click()
            answer(begun, 0, words="Google refused it.")
            expect(page.locator(f"{MAIN}-again")).to_be_visible()
        if state in ("list", "nomatch", "found"):
            opened(page, begun)
        if state == "nomatch":
            panel(page).locator("[data-picker-filter]").fill("nowhere")
            expect(panel(page).locator("[data-picker-empty]")).to_be_visible()
        if state == "found":
            page.locator(f"{MAIN}-id").fill("visits@example.org")
            page.locator(f"{MAIN}-look").click()
            answer(begun, 1, {"visits@example.org": Found("Visits")})
            expect(panel(page).get_by_role("radio", name="Visits")).to_be_checked()
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        small = page.evaluate(
            """() => Array.from(document.querySelectorAll(
                ".picker .btn, .picker .input, .picker .check"))
              .map((el) => el.getBoundingClientRect())
              .filter((box) => box.width && Math.min(box.width, box.height) < 24)
              .length"""
        )
        assert small == 0
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()
