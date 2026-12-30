"""Whose answer the Family form asks for, once the page is scrolled (#4303).

A Member's name stands at the top of their page only. After Edit on Review, a
Ministry ticked far down the list and a stop on another page, the first name is
on a phone's screen all the same.
"""

from copy import deepcopy
from datetime import timedelta

import pytest

from ..family_pages_cases import written
from .conftest import NOW
from .test_family_heard import HEAR, heard
from .test_family_ministry import ministry_form, namesakes
from .test_family_page_order import opened
from .test_family_questions import asking, pledge
from .test_family_response import expect, member_field, review, show
from .test_family_translated import translate
from .test_member_requests import capture, fill_new
from .waits import painted, same_place

both_engines = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)
# A phone's width and height and the page's text size.
phones = pytest.mark.parametrize(
    "phone", [(360, 740, 16), (320, 640, 16), (390, 844, 32)], ids=str
)
# Whether words of ``element`` that hold ``name`` lie in the window, above the
# button row or in it, and are not cut before the name's end.
IN_SIGHT = """(element, name) => {
  const dock = document.querySelector(".family-dock");
  const bar = dock.contains(element) ? innerHeight : dock.getBoundingClientRect().top;
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const text = walker.currentNode, from = text.data.indexOf(name);
    if (from < 0 || text.parentElement.closest(".visually-hidden, [hidden]")) continue;
    const range = document.createRange();
    range.setStart(text, from);
    range.setEnd(text, from + name.length);
    const words = range.getBoundingClientRect();
    const box = text.parentElement.getBoundingClientRect();
    if (words.width && words.top >= 0 && words.bottom <= bar + 1
        && words.right <= Math.min(innerWidth, box.right + 1)) return true;
  }
  return false;
}"""


def in_sight(locator, name):
    """Whether ``name`` can be read on the screen, somewhere in ``locator``."""
    return locator.evaluate(IN_SIGHT, name)


def household():
    """Alex, Benedict and Clare, and sixty Ministries to join; Alex is in one."""
    form = ministry_form()
    form["ministries"]["options"] = [
        {"id": 4, "name": "Choir"},
        *({"id": 100 + n, "name": f"Ministry {n:02}"} for n in range(60)),
    ]
    [alex] = form["members"]
    for key, name in (("4", "Benedict"), ("5", "Clare")):
        form["members"].append(deepcopy(alex) | {"id": key})
        first = {"members": form["members"][-1:]}
        member_field(first, "first_name")["value"] = name
        form["ministries"]["members"][key] = {"current": [], "join": [], "leave": []}
    return form


def on_phone(page, origin, phone, form=None, submit=None):
    """Open the form on ``phone``; the page errors seen from then on."""
    width, height, text = phone
    page.set_viewport_size({"width": width, "height": height})
    errors = opened(page, origin, form or household(), submit)
    page.evaluate("s => { document.documentElement.style.fontSize = s; }", f"{text}px")
    return errors


# ----- Edit on Review -----


@both_engines
@phones
def test_edit_opens_a_member_at_the_name(page, component_origin, phone):
    """As Next opens the page; the browser's Back returns to Review."""
    errors = on_phone(page, component_origin, phone)
    assert review(page)
    page.get_by_role("button", name="Edit Benedict Sample").click()
    name = page.get_by_role("heading", name="Benedict Sample", level=1)
    expect(name).to_be_focused()
    assert page.evaluate("window.scrollY") == 0
    assert in_sight(name, "Benedict")
    expect(page.locator("#member-4-card-ok")).to_be_checked()
    page.go_back()
    expect(page.get_by_role("heading", name="Review and submit")).to_be_focused()
    assert not errors


# ----- Choosing Ministries -----

# Where the words of each row of the open list stand, and of the ticked rows'
# "for Benedict": [kind, top, bottom] in the list's order.
ROWS = """() => [...document.querySelectorAll(
    "[data-page]:not([hidden]) .ministry-join > div > *")]
  .filter((e) => e.getClientRects().length)
  .map((e) => {
    const range = document.createRange();
    range.selectNodeContents(e);
    const words = range.getBoundingClientRect();
    return [e.tagName, words.top, words.bottom];
  })"""


def choices(page, member):
    """A Member's Ministry choices, shown, with the list to join open."""
    details = page.locator(f"#member-{member}-ministry-details")
    show(page, details)
    if details.locator("details").get_attribute("open") is None:
        details.locator("summary").click()
    expect(details.get_by_label("Search ministries")).to_be_visible()
    return details


def centered(page, locator):
    """Scroll ``locator`` to the middle of the window, as a thumb would."""
    locator.evaluate("e => e.scrollIntoView({block: 'center'})")
    painted(page)


def heading(details):
    """The heading of a Member's Ministry choices."""
    return details.get_by_role("heading", level=2)


@both_engines
@phones
def test_a_tick_says_for_whom(page, component_origin, phone):
    """By scrolling and by search; no row moves, the words lie over none, and
    what is sent holds the tick alone."""
    sent = []
    errors = on_phone(page, component_origin, phone, submit=capture(sent))
    details = choices(page, "4")
    expect(heading(details)).to_have_text("Ministry choices for Benedict")
    centered(page, heading(details))
    assert in_sight(heading(details), "Benedict")

    box = details.locator("#ministry-4-join-130")
    centered(page, box)
    before = page.evaluate(ROWS)
    box.click()
    painted(page)
    after = page.evaluate(ROWS)
    assert same_place(
        [row[1:] for row in after if row[0] != "SPAN"], [row[1:] for row in before]
    )
    [at] = [n for n, row in enumerate(after) if row[0] == "SPAN"]
    assert after[at - 1][2] <= after[at][1] + 1
    assert after[at][2] <= after[at + 1][1] + 1
    assert in_sight(details.locator(".ministry-join > div"), "Benedict")
    # The box keeps its own name, and the search does not find the words.
    expect(box).to_have_accessible_name("Ministry 30")
    search = details.get_by_label("Search ministries")
    search.fill("Benedict")
    assert [row[0] for row in page.evaluate(ROWS)] == ["P"]

    search.fill("41")
    row = details.locator("label:has(#ministry-4-join-141)")
    row.click()
    painted(page)
    assert in_sight(details, "Benedict")
    row.click()
    assert [row[0] for row in page.evaluate(ROWS)] == ["LABEL"]
    joining = details.locator(".ministry-joining")
    expect(joining.locator("p")).to_have_text("Joining for Benedict:")
    expect(joining.locator("li")).to_have_text(["Ministry 30"])
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!")).to_be_visible()
    [answers] = sent
    assert answers["ministries"]["members"]["4"] == {"join": [130], "leave": []}
    assert not errors


@both_engines
@pytest.mark.parametrize("width", [320, 360, 1366])
def test_the_words_follow_the_name_and_nothing_moves(page, component_origin, width):
    """Typed, long, cleared, and one that another person has too."""
    errors = on_phone(page, component_origin, (width, 844, 16))
    details = choices(page, "4")
    details.locator("#ministry-4-join-101").check()
    first = show(page, page.locator("#member-4-first_name"))
    first.focus()
    painted(page)
    line = details.locator(".ministry-joining p")
    tag = details.locator(".ministry-join > div > .for-whom:visible")
    height = "e => e.getBoundingClientRect().height"
    before = [heading(details).evaluate(height), line.evaluate(height)]
    place = first.bounding_box()
    for typed, shown in (
        ("Bo", "Bo"),
        ("Alexandrina-Wilhelmina " * 4, ("Alexandrina-Wilhelmina " * 4).strip()),
        ("", "this person"),
        ("clare", "clare Sample"),
        ("Rose", "Rose"),
    ):
        first.fill(typed)
        painted(page)
        expect(heading(details)).to_have_text(f"Ministry choices for {shown}")
        expect(line).to_have_text(f"Joining for {shown}:")
        expect(tag).to_have_text(f"for {shown}")
        after = [heading(details).evaluate(height), line.evaluate(height)]
        assert same_place(after, before), typed
        assert same_place(first.bounding_box(), place), typed
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        named = line.locator("[translate=no]")
        expect(named).to_have_text([shown] if typed else [])
        # The other person of that name is told apart too, and no longer.
        expect(page.locator("#member-5-ministry-details h2")).to_have_text(
            "Ministry choices for Clare" + (" Sample" if typed == "clare" else "")
        )
    translate(page, {"Rose": "Rosa", "for ": "para "})
    expect(line).to_have_text("Joining para Rose:")
    first.fill("Ruth")
    expect(line).to_have_text("Joining para Ruth:")
    assert not errors


@both_engines
@pytest.mark.parametrize("census", [True, False])
def test_two_people_with_one_name_are_told_apart(page, component_origin, census):
    """A father and son: what tells them apart is never cut."""
    form = ministry_form(census=census)
    names = namesakes(form, "Montgomery")
    if census:
        names = ["Alex (born 1960)", "Alex Jr. (born 1990)"]
    errors = on_phone(page, component_origin, (320, 640, 16), form)
    for member, name in zip(("3", "5"), names, strict=True):
        details = choices(page, member)
        expect(heading(details)).to_have_text(f"Ministry choices for {name}")
        details.locator(f"#ministry-{member}-join-9").check()
        line = details.locator(".ministry-joining p")
        expect(line).to_have_text(f"Joining for {name}:")
        for words in (heading(details), details.locator("details"), line):
            centered(page, words)
            assert not census or in_sight(words, name.removeprefix("Alex"))
    assert not errors


@both_engines
def test_a_new_person_without_a_name_yet(page, component_origin):
    """ "This person" until there is a name."""
    errors = on_phone(page, component_origin, (320, 640, 16))
    added = fill_new(page)
    details = page.locator(f'[data-page="member-{added}"] .ministry-panel')
    details.locator("summary").click()
    details.locator(f"#ministry-{added}-join-120").check()
    first = page.locator(f"#member-{added}-first_name")
    line = details.locator(".ministry-joining p")
    for typed, shown in (("", "this person"), ("Rose", "Rose")):
        first.fill(typed)
        expect(line).to_have_text(f"Joining for {shown}:")
        expect(details.locator(".ministry-join .for-whom:visible")).to_have_text(
            f"for {shown}"
        )
    assert not errors


@both_engines
def test_a_change_of_the_choices_is_heard_once(page, component_origin):
    """With the name; not while a name is typed, nor when the last tick goes."""
    page.clock.install(time=NOW)
    errors = on_phone(page, component_origin, (320, 640, 16))
    details = choices(page, "4")
    status = details.locator(".ministry-panel > [role=status]")
    expect(details.locator("[aria-live]")).to_have_count(0)
    status.evaluate(HEAR)
    page.clock.pause_at(NOW + timedelta(minutes=2))
    for number in (101, 102):
        details.locator(f"#ministry-4-join-{number}").check()
        page.clock.run_for(1_000)
    page.clock.run_for(5_000)
    expect(status).to_have_text("")
    show(page, page.locator("#member-4-first_name")).fill("Rose")
    page.clock.run_for(1_000)
    for number in (101, 102):
        details.locator(f"#ministry-4-join-{number}").uncheck()
        page.clock.run_for(1_000)
    # Where the browser translates the page, in the words shown (#4207).
    details.locator("#ministry-4-join-103").check()
    translate(page, {"Joining": "Se une", "for ": "para ", "Ministry 03": "Coro"})
    page.clock.run_for(1_000)
    assert heard(page) == [
        "Joining for Benedict: Ministry 01",
        "Joining for Benedict: Ministry 01, Ministry 02",
        "Joining for Rose: Ministry 02",
        "Se une para Rose: Coro",
    ]
    assert not errors


# ----- A stop on another page -----

small_print = pytest.mark.parametrize(
    "phone",
    [(360, 740, 16), (320, 640, 16), (390, 844, 32), (320, 640, 32)],
    ids=str,
)
# An element's words without those for screen readers only.
SEEN = """(element) => {
  const copy = element.cloneNode(true);
  copy.querySelectorAll(".visually-hidden").forEach((hidden) => hidden.remove());
  return copy.textContent;
}"""
# How much of an element a finger can reach above the button row, in pixels.
REACH = """(element) => {
  const box = element.getBoundingClientRect();
  const bar = document.querySelector(".family-dock").getBoundingClientRect().top;
  const top = Math.max(box.top, 0), bottom = Math.min(box.bottom, bar);
  const hit = document.elementFromPoint((box.left + box.right) / 2, (top + bottom) / 2);
  return hit === element || element.contains(hit) ? bottom - top : 0;
}"""


def bar(page):
    """Where the bar along the bottom of the window stands."""
    return page.locator(".family-dock").bounding_box()


@both_engines
@small_print
def test_a_stop_on_another_page_says_whose_it_is(page, component_origin, phone):
    """The note is seen when Review's check moved there, never when Next or
    Review stops on the page that is open. It says only whose page it is, goes
    with the answer and leaves no empty strip, and nothing moves."""
    form = household()
    form["service"] = {
        "talent_options": [],
        "members": {key: {"cannot_serve": key == "5"} for key in ("3", "4", "5")},
        "proposed_members": {},
    }
    errors = on_phone(page, component_origin, phone, form)
    assert review(page)
    page.get_by_role("button", name="Back to edit").click()
    # Unticking brings back Clare's question, which nobody has answered.
    page.locator('[data-step-link="member-5"]').dispatch_event("click")
    page.locator("#service-5-cannot-serve").uncheck()
    note = page.locator("[data-nav-error]")
    page.get_by_role("button", name="Next", exact=True).click()
    answer = page.locator("#member-5-ministry-card-ok")
    expect(answer).to_be_focused()
    assert note.evaluate("e => e.getBoundingClientRect().width") <= 1
    row = bar(page)

    page.locator("[data-step-link]").first.dispatch_event("click")
    page.locator("[data-step-review]").dispatch_event("click")
    expect(answer).to_be_focused()
    painted(page)
    assert note.evaluate(SEEN) == "Please check the “Clare Sample” page."
    assert in_sight(note, "Clare")
    expect(note.locator("[translate=no]")).to_have_text("Clare Sample")
    # Heard: the question's own message, then the note, which adds to it.
    question = "Would this person like to join a ministry?"
    words = f"Please check “{question}” on the “Clare Sample” page."
    expect(note).to_have_text(words)
    message = page.locator("#member-5-ministry-card-error")
    ask = message.inner_text().strip()
    expect(answer).to_have_accessible_description(f"{ask} {words}")
    # The taller bar covers neither the answer nor, but for large text, where the
    # question alone fills what is left, the message.
    choice = page.locator("label:has(> #member-5-ministry-card-ok)")
    assert choice.evaluate(REACH) >= 44
    if phone[2] == 16:
        assert in_sight(message, ask.split(".")[0])
    # Where a finger finds it: click() would first scroll a large choice.
    place = answer.bounding_box()
    page.mouse.click(place["x"] + 10, place["y"] + place["height"] / 2)
    expect(answer).to_be_checked()
    painted(page)
    expect(note).to_be_hidden()
    expect(answer).not_to_have_accessible_description(words)
    assert same_place(answer.bounding_box(), place)
    assert same_place(bar(page), row)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="Next", exact=True).click()
    expect(page.locator('[data-page="member-5"]')).to_be_hidden()
    assert not errors


@both_engines
def test_a_very_long_question_on_another_page_can_be_answered(page, component_origin):
    """The parish's own, of 300 characters, on a small phone with large text: the
    note would fill the screen if it showed the question."""
    long = ("Which of our ministries would you like to hear about " * 6)[:299] + "?"
    form = asking(
        written(3, "own_1", mandatory=True, words=long), earlier={"3": "Hello"}
    )
    errors = on_phone(page, component_origin, (320, 640, 32), form)
    pledge(page)
    assert review(page)
    page.get_by_role("button", name="Edit Our building", exact=True).click()
    answer = page.locator("#question-3")
    answer.fill("")
    page.locator("[data-step-link]").last.dispatch_event("click")
    page.get_by_role("button", name="Next", exact=True).click()
    expect(answer).to_be_focused()
    painted(page)
    note = page.locator("[data-nav-error]")
    assert note.evaluate(SEEN) == "Please check the “Our building” page."
    expect(note).to_have_text(f"Please check “{long}” on the “Our building” page.")
    assert in_sight(note, "Our building")
    assert answer.evaluate(REACH) >= 44
    tall = bar(page)
    page.keyboard.type("All of them")
    expect(answer).to_have_value("All of them")
    expect(note).to_be_hidden()
    painted(page)
    assert bar(page)["height"] < tall["height"]
    assert answer.evaluate(REACH) >= 44
    page.get_by_role("button", name="Next", exact=True).click()
    expect(page.locator('[data-page="own_1"]')).to_be_hidden()
    assert not errors
