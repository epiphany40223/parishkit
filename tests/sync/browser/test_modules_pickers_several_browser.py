"""Choosing several references in a browser, and the picker's states under
axe (#2217), against a made-up module whose records hold lists of ministries
(``fake_module.planned.TEAMS``). No service is asked: the test ends each
lookup itself. What the picker for one does too is tested there
(``test_modules_pickers_browser``).

Sync UI spec, "Entity picker"; UI-R-010, UI-R-011, UI-A-002, UI-A-004.
"""

import pytest
from playwright.sync_api import expect

from parishkit.sync.modules import lookups, pickers
from parishkit.sync.modules.names import Found

from ..test_modules_pickers_several import (  # noqa: F401
    ministries,
    move,
    saw,
    stored,
    team,
    teams,
)
from .conftest import ENGINES, STILL, axe_violations, visit
from .test_modules_browser import SCHEMES, WIDTHS
from .test_modules_pickers_browser import (  # noqa: F401
    Gate,
    answer,
    answer_now,
    begun,
)

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("ministries"),
]

F = "#f-ministries"
NAMES = ["Bell Choir", "Greeters", "Lectors", "Ushers"] + [
    f"Team {number:02}" for number in range(1, 21)
]
LISTED = {100 + place: Found(name) for place, name in enumerate(NAMES)}
IDS = {found.name: number for number, found in LISTED.items()}
MORE = {900: Found("Visitors")}


def show(page, url):
    """Open a page whose clock can run ahead (``answer_now``)."""
    page.clock.install()
    visit(page, url)


def panel(page, field=F):
    """The field's panel."""
    return page.locator(f"{field}-panel")


def line(page, field=F):
    """The panel's line: how many there are, and how many are chosen."""
    return page.locator(f"{field}-count-outcome")


def box(page, name, field=F):
    """An entry's checkbox."""
    return panel(page, field).get_by_role("checkbox", name=name)


def press(page, name, field=F):
    """Press one of the panel's buttons."""
    panel(page, field).get_by_role("button", name=name, exact=True).click()


def opened(page, begun, field=F, found=LISTED):  # noqa: F811
    """Open the picker, with its list in it."""
    number = len(begun)
    page.locator(f"{field}-change").click()
    answer_now(page, begun, number, found)
    expect(line(page, field)).to_contain_text(f"{len(found)} ministries.")


def chips(page, field=F):
    """What the field's chips that aren't removed say, those in view."""
    found = page.locator(f"{field} [data-picker-chip]:not([data-chip-removed])")
    return found.locator("visible=true").all_inner_texts()


def known(*chosen, **fields):
    """A team with these ministries, whose names Sync knows; its page."""
    address = team(*(IDS[name] for name in chosen), **fields)
    saw({IDS[name]: name for name in chosen})
    return address


def names_of(address):
    """The names of the ministries a team is stored with."""
    return [LISTED[each].name for each in stored(address)]


def save(page):
    """Save, and wait until it is."""
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")


def test_a_kind_without_a_search_by_id(
    page,
    app,
    begun,  # noqa: F811
    monkeypatch,
    axe_source,
):
    """As ministries have none: that part is out of sight, and all else works
    without it, a list that came empty too."""
    monkeypatch.delitem(pickers.WHERE_IDS, "ps_ministry")
    address = known("Lectors")
    show(page, app.url(address))
    opened(page, begun, found={})
    expect(panel(page)).to_contain_text("ParishSoft has no ministries for your parish.")
    press(page, "Cancel")
    opened(page, begun)
    expect(page.locator(f"{F}-id")).to_be_hidden()
    expect(page.locator(f"{F}-look")).to_be_hidden()
    expect(panel(page)).not_to_contain_text("by its ID", use_inner_text=True)
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 800})
        assert axe_violations(page, axe_source) == [], width
    box(page, "Ushers").check()
    press(page, "Done")
    save(page)
    assert names_of(address) == ["Lectors", "Ushers"]


def test_another_organizations_rows_go(page, app, begun):  # noqa: F811
    """With what was ticked among them, which the line says, and the focus
    that one of them had. A number may be another ministry's there."""
    address = known("Lectors")
    show(page, app.url(address))
    opened(page, begun)
    press(page, "Cancel")
    gate = Gate(page)
    page.locator(f"{F}-change").click()
    gate.wait()
    box(page, "Ushers").check()  # of the list from before
    move(8)
    gate.open()
    expect(panel(page).get_by_role("checkbox")).to_have_count(0)
    expect(panel(page).locator("[data-picker-filter]")).to_be_focused()
    other = {IDS["Ushers"]: Found("Bell Ringers"), 800: Found("Cantors")}
    answer_now(page, begun, 1, other)
    expect(line(page)).to_have_text(
        "2 ministries. 1 chosen. It isn't on this list. "
        "This is another list now: choose again."
    )
    expect(box(page, "Bell Ringers")).not_to_be_checked()
    box(page, "Cantors").check()
    expect(line(page)).not_to_contain_text("choose again")
    press(page, "Done")
    save(page)
    assert stored(address) == [IDS["Lectors"], 800]


def test_what_was_taken_from_another_organizations_list_is_refused(
    page,
    app,
    begun,  # noqa: F811
):
    """Done took it before the change. Save says to choose it again, and so the
    one that was there, which Done took from that list too."""
    address = known("Lectors")
    show(page, app.url(address))
    opened(page, begun)
    box(page, "Ushers").check()
    press(page, "Done")
    move(8)
    page.locator("#cf-save").click()
    mark = page.locator(f"{F}-error")
    expect(mark).to_contain_text("Choose Lectors and Ushers again, or remove them")
    assert chips(page) == ["Lectors", "Ushers"]
    assert names_of(address) == ["Lectors"]
    other = {IDS["Ushers"]: Found("Bell Ringers"), IDS["Lectors"]: Found("Lectors")}
    opened(page, begun, found=other)
    press(page, "Done")
    expect(mark).to_have_text("")
    save(page)
    assert names_of(address) == ["Lectors", "Ushers"]  # by their numbers
    assert chips(page) == ["Bell Ringers", "Lectors"]


def test_several_are_chosen_from_the_list_and_saved(page, app, begun):  # noqa: F811
    """The chips change on Done alone, by name; what was stored stays first."""
    address = known("Lectors")
    show(page, app.url(address))
    opened(page, begun)
    expect(box(page, "Lectors")).to_be_checked()
    expect(line(page)).to_have_text("24 ministries. 1 chosen.")
    box(page, "Ushers").check()
    box(page, "Greeters").check()
    expect(line(page)).to_have_text("24 ministries. 3 chosen.")
    assert chips(page) == ["Lectors"]
    press(page, "Done")
    expect(page.locator(f"{F}-change")).to_be_focused()
    assert chips(page) == ["Greeters", "Lectors", "Ushers"]
    expect(page.locator(F)).to_contain_text("3 chosen")
    save(page)
    assert names_of(address) == ["Lectors", "Greeters", "Ushers"]
    assert chips(page) == ["Greeters", "Lectors", "Ushers"]


def test_cancel_drops_the_ticks_and_leaves_no_change(page, app, begun):  # noqa: F811
    """Also for the next opening."""
    show(page, app.url(known("Lectors")))
    opened(page, begun)
    press(page, "Select all shown")
    expect(line(page)).to_have_text("24 ministries. 24 chosen.")
    press(page, "Cancel")
    assert chips(page) == ["Lectors"]
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")
    page.locator(f"{F}-change").click()
    expect(line(page)).to_have_text("24 ministries. 1 chosen.")
    expect(box(page, "Ushers")).not_to_be_checked()


def test_all_shown_are_selected_or_cleared_and_ticks_outlive_a_filter(
    page,
    app,
    begun,  # noqa: F811
):
    """What the filter hides stays as it is."""
    address = known("Lectors", "Team 03")
    show(page, app.url(address))
    opened(page, begun)
    search = panel(page).locator("[data-picker-filter]")
    search.fill("team 1")
    expect(line(page)).to_have_text("10 of 24 shown. 2 chosen in all.")
    press(page, "Select all shown")
    expect(line(page)).to_have_text("10 of 24 shown. 12 chosen in all.")
    search.fill("team 0")
    expect(line(page)).to_have_text("9 of 24 shown. 12 chosen in all.")
    expect(box(page, "Team 03")).to_be_checked()
    press(page, "Clear shown")
    expect(line(page)).to_have_text("9 of 24 shown. 11 chosen in all.")
    search.fill("nobody")
    expect(line(page)).to_have_text("0 of 24 shown. 11 chosen in all.")
    press(page, "Select all shown")
    press(page, "Done")
    save(page)
    assert names_of(address) == ["Lectors"] + [f"Team {n}" for n in range(10, 20)]


def boxes(page):
    """Where each chip, Change and the field's end are."""
    page.evaluate(STILL)
    return page.evaluate(
        """() => Array.from(document.querySelectorAll(
             "#f-ministries [data-picker-chip], #f-ministries-change"), (el) => {
               const box = el.getBoundingClientRect();
               return [box.left, box.top + window.scrollY, box.width];
           }).flat()"""
    )


def test_a_removed_chip_stays_in_its_place_until_the_save(page, app):
    """So no other slides under the pointer, a double click removes one, and
    it can be put back, which leaves nothing to save."""
    address = known("Lectors", "Bell Choir", "Greeters")
    show(page, app.url(address))
    before = boxes(page)
    page.get_by_role("button", name="Remove Bell Choir").dblclick()
    back = page.get_by_role("button", name="Put back Bell Choir")
    expect(back).to_be_focused()
    chip = page.locator(f'{F} [data-picker-chip="{IDS["Bell Choir"]}"]')
    assert "removed" in chip.aria_snapshot()
    said = page.locator(F).get_by_role("status")
    expect(said).to_have_text("2 chosen, 1 removed")
    assert boxes(page) == pytest.approx(before, abs=0.5)
    assert chips(page) == ["Greeters", "Lectors"]
    expect(page.locator("#cf-status-reason")).to_have_text("")
    back.click()
    assert "removed" not in chip.aria_snapshot()
    assert chips(page) == ["Bell Choir", "Greeters", "Lectors"]
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")
    page.get_by_role("button", name="Remove Bell Choir").press("Enter")
    save(page)
    assert names_of(address) == ["Lectors", "Greeters"]
    expect(page.locator(F)).not_to_contain_text("Bell Choir")


def test_a_chip_removed_while_the_panel_is_open_loses_its_tick(page, app, begun):  # noqa: F811
    """Cancel leaves it removed, as it was the field that was changed."""
    show(page, app.url(known("Lectors", "Greeters")))
    opened(page, begun)
    page.get_by_role("button", name="Remove Greeters").click()
    expect(box(page, "Greeters")).not_to_be_checked()
    expect(line(page)).to_have_text("24 ministries. 1 chosen.")
    box(page, "Lectors").uncheck()
    box(page, "Lectors").check()  # so it is a tick of this opening too
    page.get_by_role("button", name="Remove Lectors").click()
    expect(box(page, "Lectors")).not_to_be_checked()
    expect(line(page)).to_have_text("24 ministries. None chosen.")
    page.get_by_role("button", name="Put back Lectors").click()
    expect(box(page, "Lectors")).to_be_checked()
    box(page, "Greeters").check()
    expect(line(page)).to_have_text("24 ministries. 2 chosen.")
    press(page, "Cancel")
    assert chips(page) == ["Lectors"]
    page.locator(f"{F}-change").click()
    expect(line(page)).to_have_text("24 ministries. 1 chosen.")
    press(page, "Done")
    expect(page.locator(f"{F} [data-picker-number]")).to_have_text("1 chosen")


def test_a_missing_one_stays_until_it_is_removed(page, app, begun):  # noqa: F811
    """Done and Clear shown drop nothing that the list doesn't show; what it
    does show is no longer marked."""
    address = known("Lectors", "Greeters")
    saw({}, gone=[IDS["Lectors"], IDS["Greeters"]])
    show(page, app.url(address))
    marked = page.locator(f"{F} .picker-chip-missing")
    expect(marked).to_have_count(2)
    found = {each: LISTED[each] for each in LISTED if each != IDS["Lectors"]}
    opened(page, begun, found=found)
    expect(line(page)).to_have_text(
        "23 ministries. 2 chosen in all. 1 of them can't be found."
    )
    press(page, "Done")
    expect(marked).to_have_count(1)
    expect(marked).to_contain_text("Lectors")
    assert chips(page) == ["Lectors", "Greeters"]
    page.locator(f"{F}-change").click()
    press(page, "Clear shown")
    press(page, "Done")
    assert chips(page) == ["Lectors"]
    page.get_by_role("button", name="Remove Lectors").click()
    save(page)
    assert stored(address) == []
    expect(page.locator(f"{F} [data-picker-gone]")).to_be_hidden()
    expect(page.locator(F)).to_contain_text("None chosen")


def test_done_without_a_tick_leaves_no_change(page, app, begun):  # noqa: F811
    """Whatever order they are stored in, and one of them twice."""
    address = known("Ushers", "Bell Choir", "Ushers")
    show(page, app.url(address))
    opened(page, begun)
    box(page, "Lectors").check()
    box(page, "Lectors").uncheck()
    press(page, "Done")
    assert chips(page) == ["Bell Choir", "Ushers"]
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")


def test_an_id_that_differs_by_case_leaves_no_change(page, app, begun):  # noqa: F811
    """The service writes a calendar's ID its own way."""
    field = "#f-rooms"
    show(page, app.url(known(rooms=["Hall@Example.org"])))
    page.locator(f"{field}-change").click()
    answer_now(page, begun, 0, {"hall@example.org": Found("Hall")})
    expect(line(page, field)).to_have_text("1 calendar. 1 chosen.")
    press(page, "Done", field)
    assert chips(page, field) == ["Hall"]
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")


def test_what_isnt_listed_but_isnt_missing_is_told_so(page, app, begun):  # noqa: F811
    """A calendar found by its ID need not be on the account's list."""
    address = known("Lectors", "Greeters", "Ushers")
    saw({}, gone=[IDS["Greeters"]])
    show(page, app.url(address))
    rest = {each: LISTED[each] for each in list(LISTED)[3:]}
    opened(page, begun, found=rest)
    expect(line(page)).to_have_text(
        "21 ministries. 3 chosen in all. 2 of them aren't on this list."
    )


def test_the_only_one_chosen_is_told_of_by_itself(page, app, begun):  # noqa: F811
    """Not as "1 of them"."""
    show(page, app.url(known("Lectors")))
    rest = {each: LISTED[each] for each in list(LISTED)[3:]}
    opened(page, begun, found=rest)
    expect(line(page)).to_have_text("21 ministries. 1 chosen. It isn't on this list.")


def look_up(page, entity_id):
    """Type an ID and press Look up."""
    page.locator(f"{F}-id").fill(str(entity_id))
    page.locator(f"{F}-look").click()


def test_all_shown_leaves_what_stands_above_the_list(page, app, begun):  # noqa: F811
    """The filter never hides what was looked up, nor does the count of those
    shown hold it: so neither button changes it."""
    show(page, app.url(known()))
    opened(page, begun)
    for number, name in ((900, "Visitors"), (901, "Hosts")):
        count = len(begun)
        look_up(page, number)
        answer_now(page, begun, count, {number: Found(name)})
        expect(box(page, name)).to_be_checked()
    panel(page).locator("[data-picker-filter]").fill("team")
    press(page, "Clear shown")
    expect(line(page)).to_have_text("20 of 24 shown. 2 chosen in all.")
    box(page, "Hosts").uncheck()
    press(page, "Select all shown")
    expect(line(page)).to_have_text("20 of 24 shown. 21 chosen in all.")
    expect(box(page, "Hosts")).not_to_be_checked()
    press(page, "Clear shown")
    press(page, "Done")
    assert chips(page) == ["Visitors"]


@pytest.mark.parametrize("sent_yet", [False, True])
def test_clearing_the_id_calls_its_look_up_off(page, app, begun, sent_yet):  # noqa: F811
    """Whether its request is out or answered: nothing is ticked, and the
    same ID typed again is one to look up."""
    show(page, app.url(known()))
    opened(page, begun)
    gate = Gate(page, only="900")
    look_up(page, 900)
    gate.wait()
    if sent_yet:
        gate.open()
        expect(page.locator(f"{F}-one [data-poll]")).to_have_count(1)
    page.locator(f"{F}-id").fill("")
    if not sent_yet:
        gate.open()
    said = page.locator(f"{F}-one-status-outcome")
    expect(said).to_have_text("")
    answer(begun, 1, MORE)
    page.clock.run_for(3000)
    expect(page.locator(f"{F}-one > *")).to_have_count(0)
    page.locator(f"{F}-id").fill("900")
    press(page, "Done")
    expect(said).to_have_text("Look this ID up first, or clear it.")
    page.locator(f"{F}-id").fill("")
    press(page, "Done")
    expect(page.locator(F)).to_contain_text("None chosen")


def test_a_second_look_up_waits_for_the_first(page, app, begun):  # noqa: F811
    """As it would take its place. What is found once another ID is typed is
    shown, and not ticked."""
    show(page, app.url(known()))
    opened(page, begun)
    look_up(page, 900)
    expect(page.locator(f"{F}-one [data-poll]")).to_have_count(1)
    look_up(page, 901)
    said = page.locator(f"{F}-one-status-outcome")
    expect(said).to_have_text("ParishSoft hasn't answered yet. Wait, or clear the ID.")
    answer_now(page, begun, 1, MORE)
    expect(said).to_have_text(
        "Found Visitors at the top of the list. What is selected stays."
    )
    expect(box(page, "Visitors")).not_to_be_checked()
    page.locator(f"{F}-look").click()
    answer_now(page, begun, 2, {901: Found("Hosts")})
    expect(box(page, "Hosts")).to_be_checked()
    lookups.reset()  # or its answer is still held
    look_up(page, 901)  # which is chosen by now, and stays so
    page.locator(f"{F}-id").fill("902")
    answer_now(page, begun, 3, {901: Found("Hosts")})
    expect(page.locator(f"{F}-one [data-picker-choice]")).to_be_checked()


def test_each_one_looked_up_is_kept(page, app, begun):  # noqa: F811
    """Above the list, and ticked, until Done; one that was unticked goes."""
    address = known()
    show(page, app.url(address))
    opened(page, begun)
    said = page.locator(f"{F}-one-status-outcome")
    for number, name in ((900, "Visitors"), (901, "Hosts"), (902, "Others")):
        count = len(begun)
        look_up(page, number)
        answer_now(page, begun, count, {number: Found(name)})
        expect(said).to_have_text(f"Found {name} and selected it. Done keeps it.")
        expect(box(page, name)).to_be_checked()
        if name == "Hosts":
            box(page, name).uncheck()
    expect(box(page, "Visitors")).to_be_checked()
    expect(box(page, "Hosts")).to_have_count(0)
    expect(line(page)).to_have_text("24 ministries. 2 chosen.")
    press(page, "Done")
    save(page)
    assert stored(address) == [902, 900]
    assert chips(page) == ["Others", "Visitors"]


def test_one_looked_up_that_is_on_the_list_too_isnt_kept_twice(page, app, begun):  # noqa: F811
    """It is ticked in the list, and there it stays."""
    show(page, app.url(known()))
    opened(page, begun)
    look_up(page, IDS["Ushers"])
    answer_now(page, begun, 1, {IDS["Ushers"]: Found("Ushers")})
    expect(box(page, "Ushers")).to_have_count(2)  # what was found, and the list's
    look_up(page, 900)
    answer_now(page, begun, 2, MORE)
    expect(box(page, "Visitors")).to_be_checked()
    expect(box(page, "Ushers")).to_have_count(1)
    expect(box(page, "Ushers")).to_be_checked()
    expect(line(page)).to_have_text("24 ministries. 2 chosen.")


def test_a_late_answer_moves_no_row_and_drops_no_tick(page, app, begun):  # noqa: F811
    """What it found is ticked all the same: of several none displaces
    another. Done before it came says so."""
    show(page, app.url(known()))
    opened(page, begun)
    look_up(page, 900)
    box(page, "Team 15").check()
    press(page, "Done")
    said = page.locator(f"{F}-one-status-outcome")
    expect(said).to_have_text("ParishSoft hasn't answered yet. Wait, or clear the ID.")
    page.evaluate(STILL)
    place = "(box) => box.getBoundingClientRect().top + window.scrollY"
    before = box(page, "Team 15").evaluate(place)
    answer_now(page, begun, 1, MORE)
    expect(said).to_contain_text("Found Visitors at the top of the list and selected")
    assert box(page, "Team 15").evaluate(place) == pytest.approx(before, abs=1)
    press(page, "Done")
    assert chips(page) == ["Team 15", "Visitors"]


def test_ticks_and_focus_stay_when_the_list_is_drawn_again(page, app, begun):  # noqa: F811
    """The last list stands there until the new one comes."""
    show(page, app.url(known("Lectors")))
    opened(page, begun)
    press(page, "Cancel")
    gate = Gate(page)
    page.locator(f"{F}-change").click()
    gate.wait()
    box(page, "Lectors").uncheck()
    box(page, "Ushers").check()
    page.evaluate(f"document.querySelector('{F}-before ul').id = 'before'")
    gate.open()
    expect(page.locator("#before")).to_have_count(0)
    expect(box(page, "Ushers")).to_be_focused()
    expect(box(page, "Ushers")).to_be_checked()
    expect(box(page, "Lectors")).not_to_be_checked()
    press(page, "Done")
    assert chips(page) == ["Ushers"]


def opened_again(page, app, begun, scroll=0):  # noqa: F811
    """The list of the last opening stands there, scrolled, and the new one is
    on its way."""
    show(page, app.url(known()))
    opened(page, begun)
    press(page, "Cancel")
    lookups.reset()
    page.locator(f"{F}-change").click()
    expect(line(page)).to_have_text("Loading ministries from ParishSoft…")
    panel(page).locator(".picker-scroll").evaluate(
        "(list, to) => { list.scrollTop = to; }", scroll
    )
    page.evaluate(STILL)
    # The list has moved under the pointer, which WebKit may notice only later:
    # the row under it would then be kept, and not the first one in view.
    page.mouse.move(0, 0)


def new_list(page, begun, more=(), gone=()):  # noqa: F811
    """The new list comes, with some more and without some. How many it has."""
    page.evaluate(f"document.querySelector('{F}-before ul').id = 'before'")
    new = {number: Found(name) for number, name in enumerate(more, 1)} | LISTED
    new = {each: found for each, found in new.items() if found.name not in gone}
    answer_now(page, begun, 1, new)
    expect(page.locator("#before")).to_have_count(0)
    expect(line(page)).to_have_text(f"{len(new)} ministries. None chosen.")
    return len(new)


# (where the list is scrolled to, what the new one lacks, and the row that is
# pressed: the first in view that both have). Rows are 32 px high.
NEWER = {
    "start": (0, (), "Bell Choir"),
    "middle": (150, ("Greeters", "Team 05"), "Team 02"),
    "gone": (150, ("Team 02",), "Team 03"),
    "end": (9999, ("Team 19", "Team 20", "Ushers"), "Team 15"),
}


@pytest.mark.parametrize("case", list(NEWER))
def test_the_first_row_in_view_stays_if_none_is_pointed_at(page, app, begun, case):  # noqa: F811
    """A list that comes a while later, with two more at its start: who presses
    that row just then ticks it, not its neighbour."""
    scroll, gone, name = NEWER[case]
    opened_again(page, app, begun, scroll)
    row = box(page, name)
    was = row.bounding_box()
    number = new_list(page, begun, ["Altar Guild", "Archive"], gone)
    assert row.bounding_box() == pytest.approx(was, abs=1)
    page.mouse.click(was["x"] + 4, was["y"] + was["height"] - 4)
    expect(row).to_be_checked()
    expect(line(page)).to_have_text(f"{number} ministries. 1 chosen.")


@pytest.mark.parametrize("by", ["pointer", "focus", "both"])
def test_the_row_pointed_at_or_in_focus_stays(page, app, begun, by):  # noqa: F811
    """Though one came between it and the first, with the list at its top. The
    pointer goes before focus."""
    opened_again(page, app, begun)
    row = box(page, "Lectors")
    was = row.bounding_box()
    if by == "focus":
        row.focus()
    elif by == "both":
        box(page, "Bell Choir").focus()
    if by != "focus":
        page.mouse.move(was["x"] + 4, was["y"] + 4)
    number = new_list(page, begun, ["Deacons"])
    assert row.bounding_box() == pytest.approx(was, abs=1)
    page.mouse.click(was["x"] + 4, was["y"] + 4)
    expect(row).to_be_checked()
    expect(line(page)).to_have_text(f"{number} ministries. 1 chosen.")


# Presses (x, y) once the rows of the last list are gone, before anything else.
PRESS_THEN = """([before, x, y]) => {
  new MutationObserver((_, seen) => {
    seen.disconnect();
    const at = document.elementFromPoint(x, y);
    window.pressed = at.closest("li").textContent.trim();
    at.dispatchEvent(
      new MouseEvent("click", { bubbles: true, cancelable: true, detail: 1 }));
  }).observe(document.querySelector(before), { childList: true });
}"""


def test_a_press_as_the_rows_move_ticks_nothing(page, app, begun):  # noqa: F811
    """The first one is gone with the list at its top, which can't scroll
    above it: so the next row is under the pointer. A moment later a press
    there counts again."""
    opened_again(page, app, begun)
    was = box(page, "Greeters").bounding_box()
    spot = [was["x"] + 4, was["y"] + 4]
    page.mouse.move(*spot)
    page.evaluate(PRESS_THEN, [f"{F}-before", *spot])
    number = new_list(page, begun, gone=["Bell Choir"])
    assert page.evaluate("window.pressed").startswith("Lectors")
    expect(panel(page).locator("[data-picker-choice]:checked")).to_have_count(0)
    page.clock.run_for(500)
    page.mouse.click(*spot)
    expect(box(page, "Lectors")).to_be_checked()
    expect(line(page)).to_have_text(f"{number} ministries. 1 chosen.")


def test_what_was_still_read_ends_if_the_next_opening_gets_no_list(page, app, begun):  # noqa: F811
    """Nothing says that it loads any more, or reads on."""
    show(page, app.url(known()))
    page.locator(f"{F}-change").click()
    expect(page.locator(f"{F}-list [data-poll]")).to_have_count(1)
    press(page, "Cancel")
    page.route("**/choices/", lambda route: route.abort())
    page.locator(f"{F}-change").click()
    expect(page.locator(f"{F}-again")).to_be_visible()
    expect(page.locator(f"{F}-list > *")).to_have_count(0)


def test_the_list_from_before_stays_if_no_new_one_comes(page, app, begun):  # noqa: F811
    """With the ticks made in it, which Done then takes: they are in view."""
    show(page, app.url(known("Lectors")))
    opened(page, begun)
    press(page, "Cancel")
    lookups.reset()
    page.locator(f"{F}-change").click()
    expect(line(page)).to_have_text("Loading ministries from ParishSoft…")
    expect(page.locator(f"{F}-list [data-poll]")).to_have_count(1)
    box(page, "Lectors").uncheck()
    box(page, "Ushers").check()
    page.clock.run_for(500)  # when a tick is counted, if the list isn't loading
    assert line(page).inner_text() == "Loading ministries from ParishSoft…"
    page.evaluate(STILL)
    place = "(box) => box.getBoundingClientRect().top + window.scrollY"
    before = box(page, "Ushers").evaluate(place)
    answer_now(page, begun, 1, words="ParishSoft didn't answer.")
    expect(line(page)).to_have_text(
        "The list couldn't be loaded again. This is the one from before."
    )
    note = panel(page).locator("[data-picker-failed]")
    expect(note).to_be_in_viewport()
    expect(note).to_contain_text("ParishSoft didn't answer. This is the list from")
    assert box(page, "Ushers").evaluate(place) == pytest.approx(before, abs=0.5)
    expect(box(page, "Ushers")).to_be_focused()
    expect(box(page, "Ushers")).to_be_checked()
    press(page, "Clear shown")
    expect(line(page)).to_have_text("24 ministries. None chosen.")
    box(page, "Greeters").check()
    press(page, "Done")
    assert chips(page) == ["Greeters"]
    page.locator(f"{F}-change").click()
    answer_now(page, begun, 2, words="ParishSoft didn't answer.")
    press(page, "Try again")
    answer_now(page, begun, 3, LISTED)
    expect(line(page)).to_have_text("24 ministries. 1 chosen.")
    expect(note).to_be_hidden()


def test_one_ticked_again_is_chosen_though_the_new_list_lacks_it(page, app, begun):  # noqa: F811
    """Its chip was removed before the panel opened."""
    show(page, app.url(known("Lectors", "Greeters")))
    opened(page, begun)
    press(page, "Cancel")
    page.get_by_role("button", name="Remove Greeters").click()
    lookups.reset()
    page.locator(f"{F}-change").click()
    box(page, "Greeters").check()
    rest = {each: LISTED[each] for each in LISTED if each != IDS["Greeters"]}
    answer_now(page, begun, 1, rest)
    expect(line(page)).to_have_text(
        "23 ministries. 2 chosen in all. 1 of them isn't on this list."
    )
    press(page, "Done")
    assert chips(page) == ["Greeters", "Lectors"]


def test_done_without_a_list_leaves_a_removed_chip_in_its_place(page, app, begun):  # noqa: F811
    """It changes nothing: the chip can still be put back."""
    show(page, app.url(known("Lectors", "Greeters")))
    page.get_by_role("button", name="Remove Greeters").click()
    page.locator(f"{F}-change").click()
    answer_now(page, begun, 0, words="ParishSoft didn't answer.")
    note = panel(page).locator("[data-picker-failed]")
    expect(note).to_contain_text("What is chosen now stays.")
    press(page, "Done")
    page.get_by_role("button", name="Put back Greeters").click()
    assert chips(page) == ["Greeters", "Lectors"]


def test_a_list_that_doesnt_come_leaves_the_field(page, app, begun):  # noqa: F811
    """Nor can what isn't there be selected."""
    show(page, app.url(known("Lectors", "Greeters")))
    page.locator(f"{F}-change").click()
    expect(line(page)).to_have_text("Loading ministries from ParishSoft…")
    select = panel(page).get_by_role("button", name="Select all shown")
    expect(select).to_have_count(0)
    answer_now(page, begun, 0, words="ParishSoft didn't answer.")
    expect(line(page)).to_have_text("ParishSoft didn't answer.")
    expect(select).to_have_count(0)
    press(page, "Done")
    assert chips(page) == ["Greeters", "Lectors"]
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")


def test_the_keyboard_moves_in_one_tab_stop(page, app, begun):  # noqa: F811
    """Arrows, Home and End move, Space ticks, Up from the first goes back to
    the filter, and Enter saves nothing."""
    show(page, app.url(known()))
    opened(page, begun)
    search = panel(page).locator("[data-picker-filter]")
    expect(search).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(box(page, "Bell Choir")).to_be_focused()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Space")
    page.keyboard.press("Enter")
    expect(box(page, "Greeters")).to_be_checked()
    expect(box(page, "Greeters")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator(f"{F}-id")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(box(page, "Greeters")).to_be_focused()
    page.keyboard.press("End")
    page.keyboard.press("ArrowDown")
    expect(box(page, "Ushers")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator(f"{F}-id")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(box(page, "Ushers")).to_be_focused()
    page.keyboard.press("Home")
    page.keyboard.press("ArrowUp")
    expect(search).to_be_focused()
    search.fill("team 2")
    page.keyboard.press("ArrowDown")
    expect(box(page, "Team 20")).to_be_focused()
    expect(panel(page)).to_be_visible()


def test_leaving_with_ticks_in_an_open_panel_asks_first(page, app, begun):  # noqa: F811
    """A tick taken back is none."""
    show(page, app.url(known("Lectors")))
    opened(page, begun)
    away = page.get_by_role("link", name="Return to Teams")
    box(page, "Ushers").check()
    away.click()
    dialog = page.locator("#leave-dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Stay").click()
    box(page, "Ushers").uncheck()
    away.click()
    expect(panel(page)).to_have_count(0)


def test_two_of_a_name_are_told_apart(page, app, begun):  # noqa: F811
    """By their IDs, as long as both are chosen."""
    show(page, app.url(known()))
    found = {1: Found("Lectors"), 2: Found("Lectors"), 3: Found("Ushers")}
    opened(page, begun, found=found)
    press(page, "Select all shown")
    press(page, "Done")
    assert chips(page) == ["Lectors 1", "Lectors 2", "Ushers"]
    page.locator(f"{F}-change").click()
    box(page, "Lectors 2").uncheck()
    press(page, "Done")
    assert chips(page) == ["Lectors", "Ushers"]


def test_choose_again_is_obeyed(page, app, begun):  # noqa: F811
    """An ID whose proof is gone is refused; Done sends it anew."""
    address = known()
    show(page, app.url(address))
    opened(page, begun)
    box(page, "Ushers").check()
    press(page, "Done")
    page.evaluate("document.querySelector('[data-picker-proof]').value = ''")
    page.locator("#cf-save").click()
    wrong = page.locator(f"{F}-error")
    expect(wrong).to_contain_text("again: Sync can't tell that it exists.")
    page.locator(f"{F}-change").click()
    expect(box(page, "Ushers")).to_be_checked()
    press(page, "Done")
    expect(wrong).to_be_empty()
    save(page)
    assert names_of(address) == ["Ushers"]


def test_an_added_source_has_a_picker_of_its_own(page, app, begun):  # noqa: F811
    """A copy of the blank one."""
    address = known()
    show(page, app.url(address))
    page.get_by_role("button", name="Add source").click()
    field = "#f-sources--n1--ministries--ministries"
    opened(page, begun, field)
    box(page, "Ushers", field).check()
    press(page, "Done", field)
    assert chips(page, field) == ["Ushers"] and chips(page) == []
    save(page)
    assert stored(address, "sources")[0]["ministries"] == [IDS["Ushers"]]


def test_many_show_twelve_until_asked_for_all(page, app, begun):  # noqa: F811
    """The count tells how many there are."""
    show(page, app.url(known()))
    opened(page, begun)
    press(page, "Select all shown")
    press(page, "Done")
    assert len(chips(page)) == 12
    every = page.locator(f"{F} [data-picker-every]")
    expect(every).to_have_text("Show all 24")
    every.click()
    assert len(chips(page)) == 24
    expect(every).to_have_text("Show fewer")
    expect(every).to_have_attribute("aria-expanded", "true")
    every.click()
    assert len(chips(page)) == 12
    page.locator(f"{F}-change").click()
    panel(page).locator("[data-picker-filter]").fill("team")
    press(page, "Clear shown")
    press(page, "Done")
    assert len(chips(page)) == 4
    expect(every).to_be_hidden()


@pytest.mark.parametrize("width", WIDTHS)
def test_nothing_moves_while_the_panel_is_open(browser_engine, app, begun, width):  # noqa: F811
    """From loading to the list, a filter, and all of it selected (UI-R-011)."""
    context = browser_engine.new_context(
        viewport={"width": width, "height": 1000}, reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()

    def tops():
        """Where the field, the tools, the list, the ID and Done are."""
        page.evaluate(STILL)
        return page.evaluate(
            """(ids) => ids.map((each) => window.scrollY +
                document.querySelector(each).getBoundingClientRect().top)""",
            [f"{F}-change", f"{F}-id"]
            + [f"{F}-panel {each}" for each in ("[data-picker-all]", ".picker-scroll")]
            + [f"{F}-panel [data-picker-done]"],
        )

    try:
        address = known("Lectors")
        saw({}, gone=[IDS["Lectors"]])
        show(page, app.url(address))
        page.locator(f"{F}-change").click()
        expect(line(page)).to_contain_text("Loading")
        before = tops()
        answer_now(page, begun, 0, {each: LISTED[each] for each in list(LISTED)[3:]})
        expect(line(page)).to_have_text("21 ministries. 1 chosen. It can't be found.")
        assert tops() == pytest.approx(before, abs=0.5)
        panel(page).locator("[data-picker-filter]").fill("team 1")
        press(page, "Select all shown")
        expect(line(page)).to_have_text(
            "10 of 21 shown. 11 chosen in all. 1 of them can't be found."
        )
        assert tops() == pytest.approx(before, abs=0.5)
    finally:
        context.close()


def test_two_thousand_can_be_chosen_and_saved(page, app, begun):  # noqa: F811
    """No parish has as many; the page stays whole."""
    address = known()
    found = {each: Found(f"A ministry {each}") for each in range(1000, 3000)}
    show(page, app.url(address))
    opened(page, begun, found=found)
    press(page, "Select all shown")
    press(page, "Done")
    expect(page.locator(F)).to_contain_text("2000 chosen")
    save(page)
    assert stored(address) == list(found)


STATES = ["few", "many", "marked", "removed", "list", "filtered"]


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", STATES)
def test_states_have_no_axe_violations(
    browser_engine,
    app,
    axe_source,
    begun,  # noqa: F811
    state,
    width,
    scheme,
):
    """Each state, at each width, in each scheme: no page scrolls sideways
    and every new control is a full-size target (UI-A-004)."""
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        source = {"type": "ministries", "ministries": [IDS["Lectors"]]}
        chosen = NAMES if state == "many" else ["Lectors", "Greeters", "Ushers"]
        address = known(*chosen, sources=[source])
        if state != "few":
            saw({IDS["Greeters"]: "Welcomers"}, gone=[IDS["Lectors"]])
        show(page, app.url(address))
        if state == "removed":
            page.get_by_role("button", name="Remove Ushers").click()
            page.get_by_role("button", name="Remove Lectors").first.click()
        if state in ("list", "filtered"):
            opened(page, begun)
        if state == "filtered":
            panel(page).locator("[data-picker-filter]").fill("team")
            press(page, "Select all shown")
            expect(line(page)).to_have_text("20 of 24 shown. 23 chosen in all.")
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        small = page.evaluate(
            """() => Array.from(document.querySelectorAll(
                ".picker button, .picker .input, .picker .check"))
              .map((el) => el.getBoundingClientRect())
              .filter((box) => box.width && Math.min(box.width, box.height) < 23.9)
              .length"""
        )
        assert small == 0
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()
        lookups.reset()
