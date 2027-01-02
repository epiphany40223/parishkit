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

from parishkit.sync.modules import lookups, names, pickers, storage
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


def show(page, url):
    """Open a page whose clock can run ahead."""
    page.clock.install()
    visit(page, url)


def answer(begun, number, *args, **more):
    """End the lookup of that number, once the server has begun it."""
    until = time.monotonic() + 5
    while len(begun) <= number and time.monotonic() < until:
        time.sleep(0.02)
    end(begun[number], *args, **more)


def answer_now(page, begun, number, *args, **more):
    """End a lookup as ``answer`` does, and let the page (``show``) read that
    now, in place of after its wait. The waits themselves are in
    test_polling_browser.py."""
    expect(page.locator("[data-picker] [data-poll]").first).to_be_attached()
    answer(begun, number, *args, **more)
    page.clock.run_for(3000)


def opened(page, begun, field=MAIN, found=LISTED):
    """Open a field's picker, with its list in it."""
    number = len(begun)
    page.locator(f"{field}-change").click()
    answer_now(page, begun, number, found)
    expect(page.locator(f"{field}-count-outcome")).to_contain_text(
        f"{len(found)} calendars."
    )


def panel(page, field=MAIN):
    """A field's panel."""
    return page.locator(f"{field}-panel")


class Gate:
    """Holds the POSTs that pickers send, until it is opened."""

    def __init__(self, page, only=""):
        self.held, self.shut = [], True
        self.page, self.only = page, only
        page.route("**/choices/", self.pass_on)

    def pass_on(self, route):
        """Hold a request, or let it go."""
        if self.shut and self.only in (route.request.post_data or ""):
            self.held.append(route)
        else:
            route.continue_()

    def wait(self, number=1):
        """Until so many are held."""
        for _ in range(100):
            if len(self.held) >= number:
                return
            self.page.wait_for_timeout(50)
        raise AssertionError(f"{len(self.held)} requests came")

    def open(self):
        """Let all go, those to come too. They pass no handler then, which
        would wait for ``answer``'s sleep."""
        self.shut = False
        for route in self.held:
            route.continue_()
        self.page.unroute("**/choices/", self.pass_on)

    def lose(self):
        """As when the connection broke; those to come go."""
        self.shut = False
        for route in self.held:
            route.abort()
        self.page.unroute("**/choices/", self.pass_on)


VISITS = {"visits@example.org": Found("Visits")}
FOUND = "Found Visits and selected it. Done keeps it."
STAYS = "Found Visits at the top of the list. What is selected stays."
ABOVE = "Found Visits at the top of the list and selected it. Done keeps it."
ASKING = "Wait for Sync to answer."


def look_up(page, entity_id="visits@example.org", field=MAIN):
    """Type an ID and press Look up."""
    page.locator(f"{field}-id").fill(entity_id)
    page.locator(f"{field}-look").click()


def ticked(page, field=MAIN):
    """The values of a panel's ticked radios: one at most."""
    return panel(page, field).evaluate(
        """(panel) => Array.from(panel.querySelectorAll("input[type=radio]:checked"),
             (radio) => radio.value)"""
    )


def hidden_by_the_list(page, name):
    """How much of an entry's row the list's scroll box cuts off, in pixels.
    Where the page itself is scrolled to is the browser's matter."""
    return (
        panel(page)
        .get_by_role("radio", name=name)
        .evaluate(
            """(radio) => {
              const row = radio.closest("label").getBoundingClientRect();
              const list = radio.closest(".picker-scroll").getBoundingClientRect();
              return Math.max(0, list.top - row.top, row.bottom - list.bottom);
            }"""
        )
    )


def test_a_look_up_pressed_while_the_list_is_asked_for_goes_after_it(page, app, begun):
    """Both answers come to their places: one group of radios, so that the
    last one ticked is what Done takes."""
    show(page, app.url(address(building())))
    gate = Gate(page)
    page.locator(f"{MAIN}-change").click()
    gate.wait()
    look_up(page)
    line = page.locator(f"{MAIN}-one-status-outcome")
    expect(line).to_have_text("Asking Google Calendar…")
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
    page.wait_for_timeout(200)
    assert len(gate.held) == 1
    gate.open()
    answer_now(page, begun, 0, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_contain_text("15 calendars.")
    answer_now(page, begun, 1, VISITS)
    assert [ids for _, ids, _ in begun] == [None, {"visits@example.org"}]
    expect(line).to_have_text(FOUND)
    assert ticked(page) == ["visits@example.org"]
    panel(page).get_by_role("radio", name="Chapel").check()
    panel(page).get_by_role("radio", name="Church").check()
    assert [ROOMS[each].name for each in ticked(page)] == ["Church"]
    panel(page).get_by_role("button", name="Done").click()
    expect(page.locator(f"{MAIN} [data-picker-name]")).to_have_text("Church")


def test_of_two_look_ups_that_wait_only_the_last_goes(page, app, begun):
    """The person has typed another ID since."""
    show(page, app.url(address(building())))
    gate = Gate(page)
    page.locator(f"{MAIN}-change").click()
    gate.wait()
    look_up(page, "first@example.org")
    look_up(page)
    gate.open()
    answer_now(page, begun, 0, LISTED)
    answer_now(page, begun, 1, VISITS)
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_have_text(FOUND)
    assert [ids for _, ids, _ in begun] == [None, {"visits@example.org"}]


def test_a_look_up_that_waits_goes_once_a_dialog_is_closed(page, app, begun):
    """Nothing of the page outside a dialog is sent while it is open."""
    show(page, app.url(address(building())))
    gate = Gate(page)
    page.locator(f"{MAIN}-change").click()
    gate.wait()
    look_up(page)
    page.locator("#leave-dialog").evaluate("(dialog) => dialog.showModal()")
    gate.open()
    answer_now(page, begun, 0, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    line = page.locator(f"{MAIN}-one-status-outcome")
    expect(line).to_have_text("Asking Google Calendar…")
    assert len(begun) == 1
    page.locator("#leave-dialog").evaluate("(dialog) => dialog.close()")
    answer_now(page, begun, 1, VISITS)
    expect(line).to_have_text(FOUND)


def test_what_was_found_stays_ticked_when_the_list_comes_later(page, app, begun):
    """The list is drawn with what was selected before it came."""
    show(page, app.url(address(building())))
    page.locator(f"{MAIN}-change").click()
    expect(page.locator(f"{MAIN}-list-reads")).to_be_attached()
    look_up(page)
    expect(page.locator(f"{MAIN}-one-reads")).to_be_attached()
    answer_now(page, begun, 1, VISITS)
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_contain_text("Found")
    answer_now(page, begun, 0, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    assert ticked(page) == ["visits@example.org"]
    assert hidden_by_the_list(page, "Visits") < 1


def test_nothing_says_to_wait_for_a_change_while_the_list_is_asked_for(
    page, app, begun
):
    """It changes nothing. Another field's picker opens meanwhile, and asks
    once it can; the closed one's look-up is dropped."""
    show(page, app.url(address(building())))
    gate = Gate(page)
    page.locator(f"{MAIN}-change").click()
    gate.wait()
    look_up(page)
    expect(page.locator("body")).not_to_contain_text("Wait for the current change")
    panel(page).get_by_role("button", name="Cancel").click()
    # Read once: a second later the reason is another one.
    assert page.locator("#cf-status-reason").inner_text() == "No changes to save."
    page.locator("#f-spare-change").click()
    expect(panel(page, "#f-spare")).to_be_visible()
    expect(page.locator("#f-spare-count-outcome")).to_have_text(LOADING)
    gate.open()
    answer_now(page, begun, 0, LISTED)
    expect(page.locator("#f-spare-count-outcome")).to_have_text("15 calendars.")
    assert len(begun) == 1  # the same list, and no look-up
    expect(page.locator("[data-unavailable~=quiet]")).to_have_count(0)


def test_a_look_up_of_a_panel_closed_since_is_dropped(page, app, begun):
    """Also when its answer comes to the panel opened again."""
    show(page, app.url(address(building())))
    opened(page, begun)
    gate = Gate(page, only="visits")
    look_up(page)
    gate.wait()
    panel(page).get_by_role("button", name="Cancel").click()
    page.locator(f"{MAIN}-change").click()
    gate.open()
    answer(begun, 1, VISITS)  # which nothing on the page reads
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_have_text("")
    expect(page.locator(f"{MAIN}-one")).to_be_empty()
    assert ticked(page) == [HALL.id]


def place(page, name):
    """How far an entry's row is under the top of the list's scroll box."""
    return (
        panel(page)
        .get_by_role("radio", name=name)
        .evaluate(
            """(radio) => radio.closest("label").getBoundingClientRect().top -
                 radio.closest(".picker-scroll").getBoundingClientRect().top"""
        )
    )


@pytest.mark.parametrize("words", ["", "room 8"], ids=["whole", "short"])
def test_a_late_answer_leaves_a_choice_made_since(page, app, begun, words):
    """And moves no row under the pointer, in a list too short to scroll
    either: the line says where what it found is."""
    show(page, app.url(address(building())))
    opened(page, begun)
    panel(page).locator("[data-picker-filter]").fill(words)
    look_up(page)
    panel(page).get_by_role("radio", name="Room 8").check()
    before = place(page, "Room 8")
    answer_now(page, begun, 1, VISITS)
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_have_text(STAYS)
    assert place(page, "Room 8") == pytest.approx(before, abs=1)
    assert [ROOMS[each].name for each in ticked(page)] == ["Room 8"]
    panel(page).get_by_role("button", name="Done").click()
    expect(page.locator(MAIN)).to_contain_text("Room 8")


def test_a_late_answer_leaves_the_list_where_it_was_scrolled_to(page, app, begun):
    """What it found is selected all the same, and the line says where it
    is. The next look-up, with no scroll since, shows what it found."""
    show(page, app.url(address(building())))
    opened(page, begun)
    look_up(page)
    scroll = "(list) => { list.scrollTop = 120; }"
    panel(page).locator(".picker-scroll").evaluate(scroll)
    before = place(page, "Library")
    answer_now(page, begun, 1, VISITS)
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_have_text(ABOVE)
    assert place(page, "Library") == pytest.approx(before, abs=1)
    assert ticked(page) == ["visits@example.org"]
    look_up(page, "other@example.org")
    answer_now(page, begun, 2, {"other@example.org": Found("Other")})
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_have_text(
        "Found Other and selected it. Done keeps it."
    )
    assert hidden_by_the_list(page, "Other") < 1


def test_a_scroll_just_before_still_looking_counts(page, app, begun):
    """The browser tells of a scroll only with its next frame. If "still
    looking" is drawn before that, it is the person's scroll all the same."""
    show(page, app.url(address(building())))
    opened(page, begun)
    look_up(page)
    reads = page.locator(f"{MAIN}-one [data-poll]")
    expect(reads.locator('[data-picker-state="running"]')).to_have_count(1)
    reads.evaluate(
        """(reads) => {
          reads.closest(".picker-scroll").scrollTop = 120;
          reads.dispatchEvent(new CustomEvent("parishkit:drawn", {bubbles: true}));
        }"""
    )
    before = place(page, "Library")
    answer_now(page, begun, 1, VISITS)
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_have_text(ABOVE)
    assert place(page, "Library") == pytest.approx(before, abs=1)


@pytest.mark.parametrize("how", ["same", "gone", "lost"])
def test_focus_stays_when_the_list_is_drawn_again(page, app, begun, how):
    """The list of the last time stands there until the new one comes, and
    stays if none does: what the person selected in it is selected and has
    focus. The filter has focus if there is no such entry any more."""
    show(page, app.url(address(building())))
    opened(page, begun)
    panel(page).get_by_role("button", name="Cancel").click()
    gate = Gate(page)
    page.locator(f"{MAIN}-change").click()
    gate.wait()
    box = panel(page).locator("[data-picker-filter]")
    box.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    room = panel(page).get_by_role("radio", name="Room 1")
    expect(room).to_be_focused()
    page.evaluate(
        """() => { document.querySelector("#f-main-before ul").id = "before"; }"""
    )
    if how == "gone":
        lookups.reset()
    if how == "lost":
        gate.lose()
        expect(page.locator(f"{MAIN}-again")).to_be_in_viewport()
        expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(
            "The list couldn't be loaded again. This is the one from before."
        )
        expect(page.locator("#before")).to_have_count(1)
    else:
        gate.open()
    if how == "gone":
        answer_now(page, begun, 1, VISITS)
        expect(page.locator(f"{MAIN}-count-outcome")).to_contain_text("1 calendar.")
    if how != "lost":
        expect(page.locator("#before")).to_have_count(0)
    if how == "gone":
        expect(box).to_be_focused()
        return
    expect(room).to_be_focused()
    expect(room).to_be_checked()


def test_a_new_list_moves_no_row_of_the_one_before(page, app, begun):
    """Nor takes focus from it, when it comes a while later."""
    show(page, app.url(address(building())))
    page.locator(f"{MAIN}-change").click()
    answer_now(page, begun, 0, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    panel(page).get_by_role("button", name="Cancel").click()
    lookups.reset()
    page.locator(f"{MAIN}-change").click()
    room = panel(page).get_by_role("radio", name="Nursery")
    room.press("Space")
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
    scroll = "(list) => { list.scrollTop = 120; }"
    panel(page).locator(".picker-scroll").evaluate(scroll)
    before = place(page, "Nursery")
    page.evaluate(
        """() => { document.querySelector("#f-main-before ul").id = "before"; }"""
    )
    answer_now(page, begun, 1, LISTED)
    expect(page.locator("#before")).to_have_count(0)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    assert place(page, "Nursery") == pytest.approx(before, abs=1)
    expect(room).to_be_focused()
    expect(room).to_be_checked()


def test_save_says_to_wait_for_a_slow_answer_and_not_for_ever(page, app, begun):
    """The panel, whose line said what is asked, is closed by then. A dead
    connection is given up."""
    record = building()
    show(page, app.url(address(record)))
    form = page.locator("#cf-pick")
    expect(form).to_have_attribute("data-inplace-limit", "20000")
    form.evaluate("""(form) => form.setAttribute("data-inplace-limit", "4000")""")
    page.locator("#f-note").fill("new words")
    gate = Gate(page)
    page.locator(f"{MAIN}-change").click()
    gate.wait()
    panel(page).get_by_role("button", name="Cancel").click()
    expect(page.locator("#cf-status-reason")).to_have_text(ASKING)
    assert description(page, "#cf-save") == [ASKING]
    page.clock.run_for(4000)
    expect(page.locator("#cf-status-reason")).to_have_text("")
    expect(page.locator("[data-unavailable~=asking]")).to_have_count(0)
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    assert stored(record)["note"] == "new words"


def test_a_request_that_was_answered_has_no_time_limit_left(page, app, begun):
    """Its list stays when the limit passes."""
    show(page, app.url(address(building())))
    page.locator("#cf-pick").evaluate(
        """(form) => form.setAttribute("data-inplace-limit", "9000")"""
    )
    opened(page, begun)  # which takes 3 seconds of them
    page.clock.run_for(9200)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    expect(page.locator(f"{MAIN}-again")).to_be_hidden()


@pytest.mark.parametrize("lost", [False, True], ids=["answered", "lost"])
def test_an_item_removed_while_its_picker_asks_leaves_the_page_well(
    page, app, begun, lost
):
    """What it asked, and what it was still to ask, is dropped. Without the
    clock of ``show``, which keeps a timer's error from the page."""
    errors = []
    page.on("pageerror", lambda error: errors.append(error))
    visit(page, app.url(address(building())))
    page.get_by_role("button", name="Add place").click()
    field = "#f-places--n1--room--room"
    gate = Gate(page)
    page.locator(f"{field}-change").click()
    gate.wait()
    look_up(page, field=field)
    page.get_by_role("button", name="Remove place 1").click()
    gate.lose() if lost else gate.open()
    expect(page.locator("#cf-pick[data-unavailable]")).to_have_count(0)
    page.locator(f"{MAIN}-change").click()
    answer(begun, 0, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    assert [ids for _, ids, _ in begun] == [None]
    assert errors == []


def test_what_an_earlier_opening_asked_says_nothing_in_a_later_one(page, app, begun):
    """Neither its list that was lost, nor its look-up that waited."""
    show(page, app.url(address(building())))
    gate = Gate(page)
    page.locator(f"{MAIN}-change").click()
    gate.wait()
    look_up(page)
    panel(page).get_by_role("button", name="Cancel").click()
    page.locator(f"{MAIN}-change").click()
    gate.lose()
    answer_now(page, begun, 0, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    expect(page.locator(f"{MAIN}-again")).to_be_hidden()
    page.wait_for_timeout(200)
    assert [ids for _, ids, _ in begun] == [None]
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_have_text("")


def test_another_look_up_takes_back_what_the_last_one_found(page, app, begun):
    """The field's own entry is selected again, in case nothing is found."""
    show(page, app.url(address(building())))
    opened(page, begun)
    look_up(page)
    answer_now(page, begun, 1, VISITS)
    expect(panel(page).get_by_role("radio", name="Visits")).to_be_checked()
    look_up(page, "gone@example.org")
    answer_now(page, begun, 2, {}, gone={"gone@example.org"})
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_contain_text(
        "shows no calendar with this ID"
    )
    expect(panel(page).get_by_role("radio", name="Visits")).to_have_count(0)
    assert ticked(page) == [HALL.id]


def test_done_keeps_a_choice_made_while_an_id_is_looked_up(page, app, begun):
    """The choice is newer, so it needn't wait for the answer."""
    show(page, app.url(address(building())))
    opened(page, begun)
    look_up(page)
    panel(page).get_by_role("radio", name="Kitchen").check()
    panel(page).get_by_role("button", name="Done").click()
    expect(panel(page)).to_be_hidden()
    expect(page.locator(MAIN)).to_contain_text("Kitchen")


def test_an_answer_about_an_id_typed_over_isnt_selected(page, app, begun):
    """The person has gone on to another."""
    show(page, app.url(address(building())))
    opened(page, begun)
    look_up(page)
    page.locator(f"{MAIN}-id").fill("other@example.org")
    answer_now(page, begun, 1, VISITS)
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_contain_text("stays.")
    assert ticked(page) == [HALL.id]


def test_a_typed_id_is_never_dropped_without_a_word(page, app, begun):
    """Not after a choice from the list either, nor while it is asked for;
    once looked up, the person may choose another."""
    show(page, app.url(address(building())))
    opened(page, begun)
    line = page.locator(f"{MAIN}-one-status-outcome")
    done = panel(page).get_by_role("button", name="Done")
    panel(page).get_by_role("radio", name="Kitchen").check()
    page.locator(f"{MAIN}-id").fill("visits@example.org")
    done.click()
    expect(line).to_have_text("Look this ID up first, or clear it.")
    page.locator(f"{MAIN}-look").click()
    expect(line).to_have_text("Asking Google Calendar…")
    done.click()
    expect(line).to_have_text(
        "Google Calendar hasn't answered yet. Wait, or clear the ID."
    )
    expect(page.locator(f"{MAIN}-id")).to_be_focused()
    answer_now(page, begun, 1, VISITS)
    expect(line).to_have_text(FOUND)
    page.locator(f"{MAIN}-id").fill("another@example.org")
    done.click()
    expect(line).to_have_text("Look this ID up first, or clear it.")
    page.locator(f"{MAIN}-id").fill("VISITS@example.org")
    panel(page).get_by_role("radio", name="Kitchen").check()
    done.click()
    expect(panel(page)).to_be_hidden()
    expect(page.locator(MAIN)).to_contain_text("Kitchen")


def test_what_cant_be_an_id_is_told_and_the_list_stays(page, app, begun):
    """With what one looks like. It wasn't looked up, so Done says so."""
    show(page, app.url(address(building())))
    opened(page, begun)
    line = page.locator(f"{MAIN}-one-status-outcome")
    look_up(page, "primary")
    expect(line).to_contain_text("looks like an email address")
    expect(panel(page).get_by_role("radio")).to_have_count(15)
    expect(page.locator(f"{MAIN}-again")).to_be_hidden()
    panel(page).get_by_role("button", name="Done").click()
    expect(line).to_have_text("Look this ID up first, or clear it.")


@pytest.mark.parametrize("how", ["refused", "lost", "dead", "not sent"])
def test_a_list_that_wasnt_asked_for_can_be_asked_for(page, app, begun, how):
    """Whatever kept the request from being answered."""
    show(page, app.url(address(building())))
    if how == "refused":
        page.route(
            "**/choices/",
            lambda route: route.fulfill(
                status=429,
                content_type="application/json",
                body='{"error": "too_soon", "message": "A moment ago."}',
            ),
        )
    if how == "lost":
        page.route("**/choices/", lambda route: route.abort())
    if how == "dead":
        page.route("**/choices/", lambda route: None)
        page.locator("#cf-pick").evaluate(
            """(form) => form.setAttribute("data-inplace-limit", "300")"""
        )
    if how == "not sent":
        page.evaluate(
            """() => ParishKitSync.addReason(
                 document.getElementById("cf-pick"), "maintenance")"""
        )
    page.locator(f"{MAIN}-change").click()
    expect(page.locator(f"{MAIN}-again")).to_be_visible()
    expect(page.locator(f"{MAIN}-count")).not_to_contain_text("Loading")
    if how in ("lost", "dead"):
        expect(page.locator(f"{MAIN}-count")).to_contain_text("didn't answer")
    page.unroute("**/choices/")
    page.locator("#cf-pick").evaluate(
        """(form) => form.setAttribute("data-inplace-limit", "20000")"""
    )
    page.evaluate(
        """() => ParishKitSync.removeReason(
             document.getElementById("cf-pick"), "maintenance")"""
    )
    assert begun == []
    page.locator(f"{MAIN}-again").click()
    answer_now(page, begun, 0, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    expect(page.locator(f"{MAIN}-again")).to_be_hidden()


def test_the_list_is_asked_for_anew_after_a_look_up(page, app, begun):
    """The form they share sends no ID then."""
    show(page, app.url(address(building())))
    page.locator(f"{MAIN}-change").click()
    answer_now(page, begun, 0, words="Google refused it.")
    expect(page.locator(f"{MAIN}-again")).to_be_visible()
    look_up(page)
    answer_now(page, begun, 1, VISITS)
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_contain_text("Found")
    page.locator(f"{MAIN}-again").click()
    answer_now(page, begun, 2, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    assert begun[2][1] is None


def test_what_was_looked_up_is_gone_when_the_panel_opens_again(page, app, begun):
    """With the ID that was typed."""
    show(page, app.url(address(building())))
    opened(page, begun)
    look_up(page)
    answer_now(page, begun, 1, VISITS)
    expect(panel(page).get_by_role("radio", name="Visits")).to_be_checked()
    panel(page).get_by_role("button", name="Cancel").click()
    page.locator(f"{MAIN}-change").click()
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    expect(panel(page).get_by_role("radio", name="Visits")).to_have_count(0)
    expect(page.locator(f"{MAIN}-id")).to_have_value("")
    expect(page.locator(f"{MAIN}-one-status-outcome")).to_have_text("")
    assert ticked(page) == [HALL.id]


def test_choose_it_again_is_obeyed_by_choosing_the_same(page, app, begun):
    """Done writes the entry's proof, and its mark goes."""
    record = building()
    show(page, app.url(address(record)))
    opened(page, begun)
    panel(page).get_by_role("radio", name="Kitchen").check()
    panel(page).get_by_role("button", name="Done").click()
    page.locator("[name='pick:main']").evaluate("(proof) => { proof.value = ''; }")
    page.locator("#cf-save").click()
    mark = page.locator(f"{MAIN}-error")
    expect(mark).to_have_text(pickers.AGAIN)
    page.locator(f"{MAIN}-change").click()
    expect(panel(page).get_by_role("radio", name="Kitchen")).to_be_checked()
    panel(page).get_by_role("button", name="Done").click()
    expect(mark).to_have_text("")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    assert ROOMS[stored(record)["main"]].name == "Kitchen"


def test_an_id_is_the_same_in_another_case(page, app, begun):
    """A calendar's: it is ticked, listed, and no change of the field."""
    show(page, app.url(address(building(main=HALL.id.upper()))))
    opened(page, begun)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    assert ticked(page) == [HALL.id]
    panel(page).get_by_role("button", name="Done").click()
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")


def test_the_words_for_a_missing_one_go_with_a_new_choice(page, app, begun):
    """They were about the one before."""
    record = building()
    names.saw("calendar", {}, asked=timezone.now(), complete=False, gone=[HALL.id])
    show(page, app.url(address(record)))
    missing = page.locator(".picker [data-picker-missing]")
    expect(missing).to_have_count(1)
    opened(page, begun, found=ROOMS | VISITS)
    panel(page).get_by_role("button", name="Cancel").click()
    expect(missing).to_have_count(1)
    page.locator(f"{MAIN}-change").click()
    panel(page).get_by_role("radio", name="Kitchen").check()
    panel(page).get_by_role("button", name="Done").click()
    expect(missing).to_have_count(0)


def test_the_count_is_said_once_the_person_stops_typing(page, app, begun):
    """Not at each letter, which a screen reader would read out."""
    show(page, app.url(address(building())))
    opened(page, begun)
    page.evaluate(
        """() => {
          const line = document.getElementById("f-main-count-outcome");
          window.said = [];
          new MutationObserver(() => window.said.push(line.textContent))
            .observe(line, { childList: true, characterData: true, subtree: true });
        }"""
    )
    page.evaluate(
        """async () => {
          const box = document.querySelector("#f-main-panel [data-picker-filter]");
          for (const typed of ["r", "ro", "roo"]) {
            box.value = typed;
            box.dispatchEvent(new Event("input", { bubbles: true }));
            await new Promise((resolve) => setTimeout(resolve, 60));
          }
        }"""
    )
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("9 of 15 shown.")
    assert set(page.evaluate("window.said")) == {"9 of 15 shown."}


def test_leaving_with_a_choice_in_an_open_panel_asks_first(page, app, begun):
    """As for any unsaved change; one that was cancelled doesn't, nor does a
    panel that only stands open."""
    url = app.url(address(building()))
    show(page, url)
    opened(page, begun)
    panel(page).get_by_role("radio", name="Kitchen").check()
    away = page.get_by_role("link", name="Return to Buildings")
    away.click()
    dialog = page.locator("#leave-dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Stay").click()
    expect(panel(page)).to_be_visible()
    panel(page).get_by_role("button", name="Cancel").click()
    away.click()
    expect(panel(page)).to_have_count(0)
    assert page.url != url
    visit(page, url)
    page.locator(f"{MAIN}-change").click()  # its list is still held
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    away.click()
    expect(panel(page)).to_have_count(0)
    assert page.url != url


def test_change_closes_an_open_panel_as_done_does(page, app, begun):
    """It is the button that opened it."""
    show(page, app.url(address(building())))
    opened(page, begun)
    panel(page).get_by_role("radio", name="Kitchen").check()
    page.locator(f"{MAIN}-change").click()
    expect(panel(page)).to_be_hidden()
    expect(page.locator(MAIN)).to_contain_text("Kitchen")


def test_one_is_chosen_from_the_list_and_saved(page, app, begun):
    """Done puts it in the field, Save keeps it, and its name stays."""
    record = building()
    show(page, app.url(address(record)))
    page.locator(f"{MAIN}-change").click()
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
    expect(page.locator(f"{MAIN}-change")).to_have_attribute("aria-expanded", "true")
    expect(panel(page).locator("[data-picker-filter]")).to_be_focused()
    answer_now(page, begun, 0, LISTED)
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
    show(page, app.url(address(building())))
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
    show(page, app.url(address(record)))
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
    show(page, app.url(address(record)))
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
    show(page, app.url(address(building())))
    page.locator(f"{MAIN}-change").click()
    answer_now(page, begun, 0, words="Google refused it.")
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("Google refused it.")
    expect(page.locator(MAIN)).to_contain_text(HALL.id)
    panel(page).get_by_role("button", name="Try again").click()
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
    expect(panel(page).locator("[data-picker-filter]")).to_be_focused()
    answer_now(page, begun, 1, LISTED)
    expect(page.locator(f"{MAIN}-count-outcome")).to_have_text("15 calendars.")
    expect(panel(page).get_by_role("button", name="Try again")).to_be_hidden()


def test_one_that_isnt_listed_is_looked_up_by_its_id(page, app, begun):
    """Enter looks it up; Done with an ID not looked up says so and stays
    open, so it is never dropped without a word."""
    record = building()
    show(page, app.url(address(record)))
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
    answer_now(page, begun, 1, {}, gone={"visits@example.org"})
    expect(line).to_contain_text("shows no calendar with this ID")
    box.press("Enter")
    answer_now(page, begun, 2, {"visits@example.org": Found("Visits")})
    expect(line).to_have_text(FOUND)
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
    show(page, app.url(address(record)))
    opened(page, begun, "#f-spare")
    unset = panel(page, "#f-spare").get_by_role("radio", name="Not set")
    panel(page, "#f-spare").locator("[data-picker-filter]").fill("room")
    expect(unset).to_be_hidden()
    panel(page, "#f-spare").locator("[data-picker-filter]").fill("")
    unset.check()
    panel(page, "#f-spare").get_by_role("button", name="Done").click()
    expect(page.locator("#f-spare")).to_have_text("None chosen")
    expect(page.locator("#f-spare-change [data-picker-verb]")).to_have_text("Choose")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    assert stored(record)["spare"] is None


def test_one_panel_is_open_at_a_time(page, app, begun):
    """Opening another closes the first as Cancel does."""
    show(page, app.url(address(building())))
    opened(page, begun)
    panel(page).get_by_role("radio", name="Nursery").check()
    page.locator("#f-spare-change").click()
    expect(panel(page)).to_be_hidden()
    expect(panel(page, "#f-spare")).to_be_visible()
    expect(page.locator("#f-spare-count-outcome")).to_have_text("15 calendars.")
    expect(page.locator(MAIN)).to_contain_text(HALL.id)
    assert description(page, "#cf-save") == [CHOOSING]


def test_save_and_preview_say_the_same_reason_once(page, app, begun):
    """On Save's line, which describes Preview too. Preview's stays empty and
    keeps its room. With another reason, such as no changes or a Preview that
    can't be, each says its own."""
    show(page, app.url(address(building())))
    own, both = page.locator("#cf-preview-reason"), page.get_by_text(CHOOSING)
    page.locator("#cf-preview").evaluate(
        """(button) => {
          button.setAttribute("data-reason-prerequisite", "Not now.");
          window.ParishKitSync.addReason(button, "prerequisite");
        }"""
    )
    expect(own).to_have_text("Not now.")
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")
    assert description(page, "#cf-preview") == ["Not now."]
    height = own.bounding_box()["height"]
    opened(page, begun)
    expect(own).to_have_text("")
    expect(both).to_have_count(1)
    assert own.bounding_box()["height"] == height
    for button in ("#cf-save", "#cf-preview"):
        assert description(page, button) == [CHOOSING]
    page.locator("#cf-save").evaluate(
        "(save) => window.ParishKitSync.addReason(save, 'maintenance')"
    )
    expect(own).to_have_text(CHOOSING)  # Save's line has other words now
    assert description(page, "#cf-preview") == [CHOOSING]
    page.locator("#cf-save").evaluate(
        "(save) => window.ParishKitSync.removeReason(save, 'maintenance')"
    )
    expect(own).to_have_text("")
    panel(page).get_by_role("button", name="Cancel").click()
    expect(own).to_have_text("Not now.")
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")
    assert description(page, "#cf-preview") == ["Not now."]


def test_an_added_item_has_a_picker_of_its_own(page, app, begun):
    """A copy of the blank one; its panel goes with its type or itself, and
    then Save waits no more."""
    record = building()
    show(page, app.url(address(record)))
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
    show(page, app.url(f"{PAGE}buildings/new/"))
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
        show(page, app.url(address(building())))
        page.locator(f"{MAIN}-change").click()
        expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
        before = tops()
        answer_now(page, begun, 0, ROOMS)
        expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(
            "14 calendars. The one chosen now isn't on this list."
        )
        assert tops() == pytest.approx(before, abs=0.5)
        assert 0.2 < cut() < 0.8
        panel(page).locator("[data-picker-filter]").fill("kitchen")
        expect(page.locator(f"{MAIN}-count-outcome")).to_contain_text("1 of 14 shown.")
        assert tops() == pytest.approx(before, abs=0.5)
        line = page.locator(f"{MAIN}-one-status-outcome")
        look_up(page)
        expect(line).to_have_text("Asking Google Calendar…")
        assert tops() == pytest.approx(before, abs=0.5)
        answer_now(page, begun, 1, VISITS)
        expect(line).to_have_text(FOUND)
        assert hidden_by_the_list(page, "Visits") < 1
        assert tops() == pytest.approx(before, abs=0.5)
        name = "Wednesday Morning Women's Communion Ministers"
        for scrolled in (False, True):
            number, each = len(begun), f"women{scrolled}@example.org".lower()
            look_up(page, each)
            if scrolled:
                panel(page).locator(".picker-scroll").evaluate(
                    "(list) => { list.scrollTop = 120; }"
                )
            answer_now(page, begun, number, {each: Found(name)})
            expect(line).to_contain_text("Communion Min… ")
            expect(line).to_contain_text("Done keeps it.")
            assert tops() == pytest.approx(before, abs=0.5)
        if width > 640:  # on a phone the words for a failure need more lines
            look_up(page, "gone@example.org")
            answer_now(page, begun, 4, {}, gone={"gone@example.org"})
            expect(line).to_contain_text("shows no calendar with this ID")
            assert tops() == pytest.approx(before, abs=0.5)
    finally:
        context.close()


STATES = ["closed", "unset", "missing", "loading", "list", "nomatch", "failed", "found"]
STATES += ["before"]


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
        show(page, app.url(address(record)))
        if state == "missing":
            expect(page.locator("[data-picker-missing]")).to_be_visible()
        if state == "loading":
            page.locator(f"{MAIN}-change").click()
            expect(page.locator(f"{MAIN}-count-outcome")).to_have_text(LOADING)
        if state == "failed":
            page.locator(f"{MAIN}-change").click()
            answer_now(page, begun, 0, words="Google refused it.")
            expect(page.locator(f"{MAIN}-again")).to_be_visible()
        if state in ("list", "nomatch", "found", "before"):
            opened(page, begun)
        if state == "before":
            panel(page).get_by_role("button", name="Cancel").click()
            lookups.reset()
            page.locator(f"{MAIN}-change").click()
            answer_now(page, begun, 1, words="Google refused it.")
            expect(page.locator(f"{MAIN}-again")).to_be_visible()
        if state == "nomatch":
            panel(page).locator("[data-picker-filter]").fill("nowhere")
            expect(panel(page).locator("[data-picker-empty]")).to_be_visible()
        if state == "found":
            page.locator(f"{MAIN}-id").fill("visits@example.org")
            page.locator(f"{MAIN}-look").click()
            answer_now(page, begun, 1, {"visits@example.org": Found("Visits")})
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
