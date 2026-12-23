"""The "cannot participate" box in the Ministry participation card (#3459).

The box comes straight after the card's heading, above the facts, as the
Financial panel's "cannot contribute" does (#3276), so nothing above it, nor
the box itself, moves when a tick hides the rest of the card and the Ministry
choices (UI-R-011). One line then names the Ministries that stop. A hidden
question is neither required nor sent (UI-R-014). A person being added has no
card: the box opens their Ministry panel and hides their choices the same way.

Each case is for a person in Ministries, one in none, or one new to the
household (``who``). What the cards share is in test_family_ministry_card.py,
and what Not now does without the box in test_family_reads_alike.py.
"""

import random
from copy import deepcopy

import pytest

from .test_family_ministry import SERVE, ministry_form
from .test_family_ministry_card import card, option
from .test_family_reads_alike import (
    ASK,
    ASK_JOIN,
    NONE,
    choose_next,
    clean,
    facts,
    open_page,
    send,
)
from .test_family_response import (
    current_page,
    expect,
    household,
    prepare,
    review,
    show,
)
from .test_family_service import service_form
from .test_member_requests import fill_new
from .waits import painted, same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

WIDTHS = pytest.mark.parametrize("width", [320, 390, 1366])
EVERYONE = pytest.mark.parametrize("who", ["in ministries", "in none", "new"])
HEADING = "Ministry participation"
CHOIR, PANTRY, USHERS = 4, 9, 12
STOPS = "Choir and Ushers will stop."
UNABLE = "Cannot participate in any ministries"
ADDED = "00000000-0000-4000-8000-000000000001"
# Where everything drawn above the box, and the box itself, is on screen.
PLACES = """() => {
  const page = document.querySelector("[data-page]:not([hidden])");
  const box = page.querySelector(".limitation input");
  const drawn = "h1, h2, dt, dd, legend, label, input, select, button";
  return [...page.querySelectorAll(drawn)]
    .filter((node) => node.getClientRects().length && (node.contains(box) ||
      node.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING))
    .map((node) => node.getBoundingClientRect())
    .map(({left, top, width, height}) => [left, top, width, height]);
}"""
# Scroll until the box is 80 px down the screen, as far as the page allows:
# near the end of a page that a tick makes much shorter.
BOX_NEAR_TOP = """() => {
  const box = document.querySelector("[data-page]:not([hidden]) .limitation input");
  window.scrollBy(0, box.getBoundingClientRect().top - 80);
  return window.scrollY;
}"""


def three_ministries(current=(), *, unable=False, census=True):
    """A form of three Ministries whose Member is in ``current``."""
    form = service_form(census=census)
    form["ministries"]["options"].append({"id": USHERS, "name": "Ushers"})
    form["ministries"]["members"]["3"].update(
        current=list(current), leave=list(current) if unable else []
    )
    form["service"]["members"]["3"]["cannot_serve"] = unable
    return form


def shown(page):
    """The form page on screen."""
    return page.locator("[data-page]:not([hidden])")


def the_box(page):
    """The "cannot participate" box of the person on screen."""
    return shown(page).locator(".limitation input")


def box_words(who):
    """The box's words for ``who``, which find it from any page."""
    return SERVE.replace("Alex", "New") if who == "new" else SERVE


def holder(page, who):
    """What the box opens: the Ministry card, or a new person's panel."""
    return shown(page).locator(".ministry-panel") if who == "new" else card(page)


def words(page, who):
    """The lines of the card or panel that a sighted Family reads."""
    lines = holder(page, who).inner_text().splitlines()
    return [line.strip() for line in lines if line.strip()]


def join(page):
    """Food pantry's box in the list of Ministries to join."""
    return shown(page).get_by_role("checkbox", name="Food pantry", exact=True)


def ministry(page, name):
    """A current Ministry's Continue and Stop."""
    return shown(page).get_by_role("group", name=name, exact=True)


def open_person(page, origin, who, *, width=390, current=(CHOIR, USHERS)):
    """Open ``who``'s page with the choices open and some made: a stop for one
    in Ministries, a join for the others. Returns what is sent, the errors, and
    a new person's id."""
    form = three_ministries(current if who == "in ministries" else ())
    sent, errors = open_page(page, origin, form, "member-3", width=width)
    option(page, "ok", "3").check()
    person = "3"
    if who == "new":
        option(page, "ok").check()
        person = fill_new(page)
        shown(page).get_by_text("Join a ministry", exact=True).click()
    else:
        option(page, "edit").check()
    if who == "in ministries":
        ministry(page, "Choir").get_by_label("Stop").check()
    else:
        join(page).check()
    return sent, errors, person


def check_ticked(page, who, stops=""):
    """Only the heading, the box and the line naming ``stops`` are left, for a
    sighted Family and for a screen reader."""
    box, held = the_box(page), holder(page, who)
    expect(box).to_be_checked()
    expect(box).to_have_accessible_description(stops)
    assert words(page, who) == [
        HEADING,
        box_words(who),
        *([stops] if stops else []),
    ]
    spoken = held.aria_snapshot()
    for hidden in ("radio", "group", "term", "searchbox", "Join"):
        assert hidden not in spoken, spoken
    expect(shown(page).get_by_role("heading", name="Ministry choices")).to_have_count(0)
    expect(shown(page).locator(".ministry-choices, .ministry-joining")).to_have_count(0)
    if who != "new":
        question = held.locator("fieldset.card-choice")
        expect(question).to_be_hidden()
        assert question.evaluate("node => node.disabled")
        assert held.locator(".ministry-panel").count() == 0


def check_open(page, who):
    """What open_person() left: the facts, the answer, the stop or the join."""
    expect(the_box(page)).not_to_be_checked()
    expect(the_box(page)).to_have_accessible_description("")
    if who != "new":
        expect(option(page, "edit")).to_be_checked()
    if who == "in ministries":
        expect(ministry(page, "Choir").get_by_label("Stop")).to_be_checked()
        expect(ministry(page, "Ushers").get_by_label("Continue")).to_be_checked()
        assert [term for term, _ in facts(page, "3-ministry")] == [
            "Ministries",
            "Stopping",
        ]
    else:
        expect(shown(page).locator(".ministry-joining")).to_contain_text("Food pantry")


@WIDTHS
@EVERYONE
def test_a_tick_moves_nothing(page, component_origin, axe_source, width, who):
    """Ticked, unticked and ticked again, with choices made: the box and all
    that is above it stay where they are, focus stays on the box, and the rest
    goes and comes back as it was."""
    _, errors, _ = open_person(page, component_origin, who, width=width)
    box = the_box(page)
    stops = STOPS if who == "in ministries" else ""
    for ticked in (True, False, True):
        painted(page)
        scrolled = page.evaluate(BOX_NEAR_TOP)
        assert scrolled > 0 or width > 1000, "a phone's page is scrolled"
        painted(page)
        places = page.evaluate(PLACES)
        box.click()
        if ticked:
            check_ticked(page, who, stops)
        else:
            check_open(page, who)
        expect(box).to_be_focused()
        painted(page)
        found = page.evaluate(PLACES)
        assert len(found) == len(places)
        assert same_place(found, places), (ticked, places, found)
        clean(page, axe_source)
    assert errors == []


@WIDTHS
@pytest.mark.parametrize("who", ["in ministries", "in none", "not now", "saved", "new"])
def test_a_tick_on_a_short_page_moves_nothing(page, component_origin, width, who):
    """The same where a form asks about Ministries alone, so that the box is
    near the top and little follows it: with no answer given, after Not now,
    for a tick saved earlier, and for a person being added."""
    current = (CHOIR, USHERS) if who in ("in ministries", "saved") else ()
    form = three_ministries(current, unable=who == "saved", census=who == "new")
    _, errors = open_page(page, component_origin, form, "member-3", width=width)
    if who == "new":
        fill_new(page)
    if who == "not now":
        option(page, "ok").check()
    box = the_box(page)
    box.scroll_into_view_if_needed()
    for ticked in (False, True, False) if who == "saved" else (True, False, True):
        painted(page)
        scrolled, places = page.evaluate("scrollY"), page.evaluate(PLACES)
        box.click()
        expect(box).to_be_checked(checked=ticked)
        expect(box).to_be_focused()
        painted(page)
        assert page.evaluate("scrollY") == pytest.approx(scrolled, abs=0.5)
        found = page.evaluate(PLACES)
        assert len(found) == len(places)
        assert same_place(found, places), (ticked, places, found)
    assert errors == []


@EVERYONE
def test_the_box_comes_straight_after_the_heading(page, component_origin, who):
    """Then the facts, set off by a thin rule, then the question."""
    _, errors, _ = open_person(page, component_origin, who)
    held = holder(page, who)
    order = held.evaluate(
        """node => [...node.children].map((child) =>
          child.classList.contains("limitation") ? "box" : child.localName)"""
    )
    assert order[:3] == ["h2", "box", "div" if who == "new" else "dl"]
    after = held.locator(".limitation + *")
    assert after.evaluate("node => getComputedStyle(node).borderTopWidth") == "1px"
    # From edge to edge of the panel, as the question's own rule.
    edge = held.evaluate("node => node.clientWidth")
    assert after.evaluate("node => node.offsetWidth") == edge
    # Once on the page, and no longer in the choices.
    expect(shown(page).locator(".limitation")).to_have_count(1)
    expect(page.locator(".ministry-choices .limitation")).to_have_count(0)
    assert errors == []


@pytest.mark.parametrize(
    ("current", "line"),
    [
        ((CHOIR,), "Choir will stop."),
        ((CHOIR, USHERS), STOPS),
        ((CHOIR, PANTRY, USHERS), "Choir, Food pantry, and Ushers will stop."),
    ],
    ids=["one", "two", "three"],
)
def test_the_line_names_only_what_stops(page, component_origin, current, line):
    """One, two or many, never a Ministry the person is not in, and not the
    Family's own choices: every current Ministry stops."""
    form = three_ministries(current)
    _, errors = open_page(page, component_origin, form, "member-3")
    the_box(page).check()
    check_ticked(page, "in ministries", line)
    assert errors == []


@pytest.mark.parametrize(
    ("current", "line"),
    [
        ((CHOIR,), "Se dejará Coro $& {ministries}."),
        ((CHOIR, USHERS), "Se dejarán Coro $& {ministries} y Ushers."),
    ],
    ids=["one", "two"],
)
def test_the_line_can_be_translated(page, component_origin, current, line):
    """Whole sentences from the page's template, one for a single Ministry and
    one for more, and the page's language joins the names. A name is never read
    as part of a pattern."""
    form = three_ministries(current)
    form["ministries"]["options"][0]["name"] = "Coro $& {ministries}"
    _, errors = open_page(page, component_origin, form, "member-3")
    root = page.locator("#family-flow")
    assert root.get_attribute("data-stops-one-text") == "{ministries} will stop."
    assert root.get_attribute("data-stops-more-text") == "{ministries} will stop."
    page.evaluate(
        """() => {
          document.documentElement.lang = "es";
          const words = document.getElementById("family-flow").dataset;
          words.stopsOneText = "Se dejará {ministries}.";
          words.stopsMoreText = "Se dejarán {ministries}.";
        }"""
    )
    the_box(page).check()
    expect(the_box(page)).to_have_accessible_description(line)
    assert errors == []


@WIDTHS
def test_a_long_name_wraps_in_the_line(page, component_origin, axe_source, width):
    """A Ministry's long name never runs past the side."""
    form = three_ministries((CHOIR,))
    name = "Maximilianaconstantinopolitana" * 3
    form["ministries"]["options"][0]["name"] = name
    _, errors = open_page(page, component_origin, form, "member-3", width=width)
    the_box(page).check()
    check_ticked(page, "in ministries", name + " will stop.")
    clean(page, axe_source)
    assert errors == []


@EVERYONE
def test_unticking_brings_back_the_familys_own_choices(page, component_origin, who):
    """Exactly its stops, its joins and its answer, however often it ticks, and
    they are what is sent."""
    sent, errors, person = open_person(page, component_origin, who)
    if who == "in ministries":
        shown(page).get_by_text("Join more ministries", exact=True).click()
        join(page).check()
    box = the_box(page)
    for _ in range(2):
        box.check()
        check_ticked(page, who, STOPS if who == "in ministries" else "")
        box.uncheck()
        if who != "new":
            expect(option(page, "edit")).to_be_checked()
        expect(shown(page).locator(".ministry-joining")).to_contain_text("Food pantry")
    assert review(page)
    send(page)
    answers = sent[0]["answers"]
    group = "proposed_members" if who == "new" else "members"
    assert answers["service"][group][person] == {"cannot_serve": False}
    assert (
        answers["ministries"][group][person]
        == {
            "in ministries": {"join": [PANTRY], "leave": [CHOIR]},
            "in none": {"join": [PANTRY], "leave": []},
            "new": {"join": [PANTRY]},
        }[who]
    )
    # A new person's household has the other Member's cards only.
    assert sent[0]["card_answers"]["ministries"] == {
        "3": "ok" if who == "new" else "edit"
    }
    assert errors == []


@pytest.mark.parametrize("who", ["in ministries", "in none"])
@pytest.mark.parametrize("answer", ["", "ok", "edit"])
def test_unticking_brings_back_the_answer(page, component_origin, who, answer):
    """The one the Family gave, or none, and Next then asks as before."""
    form = three_ministries((CHOIR, USHERS) if who == "in ministries" else ())
    _, errors = open_page(page, component_origin, form, "member-3")
    option(page, "ok", "3").check()
    if answer:
        option(page, answer).check()
    the_box(page).check()
    the_box(page).uncheck()
    for value in ("ok", "edit"):
        expect(option(page, value)).to_be_checked(checked=value == answer)
    expect(shown(page).locator(".ministry-panel")).to_be_visible(
        visible=answer == "edit"
    )
    choose_next(page)
    if answer:
        assert current_page(page) != "member-3"
    else:
        expect(page.locator("#member-3-ministry-card-error")).to_have_text(
            ASK if who == "in ministries" else ASK_JOIN
        )
    assert errors == []


@EVERYONE
def test_ticked_the_card_asks_nothing(page, component_origin, who):
    """Next goes straight on, with no answer asked for or sent, the hidden
    parts are out of the tab order, and Review says what it said before."""
    sent, errors, person = open_person(page, component_origin, who)
    the_box(page).check()
    expect(the_box(page)).to_be_focused()
    page.keyboard.press("Tab")
    after = page.get_by_role("button", name="Add a household member", exact=True)
    expect(after).to_be_focused()
    here = current_page(page)
    choose_next(page)
    assert current_page(page) != here
    assert review(page)
    name = "New Household" if who == "new" else "Alex Sample"
    box = page.locator(".review-panel", has_text=name).locator(".review-box")
    rows = box.evaluate(
        # A term names every value under it, so each value is a row.
        """node => { let term = ""; const rows = [];
          node.querySelectorAll("dt, dd").forEach((item) => {
            const text = item.textContent.trim();
            if (item.tagName === "DT") term = text; else rows.push([term, text]);
          });
          return rows; }"""
    )
    said = [row for row in rows if "inistr" in row[0] or row[0] == "Limitations"]
    stopping = [["Stopping ministry", "Choir"], ["Stopping ministry", "Ushers"]]
    assert said == [
        ["Limitations", UNABLE],
        *(stopping if who == "in ministries" else []),
    ]
    send(page)
    answers = sent[0]["answers"]
    group = "proposed_members" if who == "new" else "members"
    assert answers["service"][group][person] == {"cannot_serve": True}
    assert (
        answers["ministries"][group][person]
        == {
            "in ministries": {"join": [], "leave": [CHOIR, USHERS]},
            "in none": {"join": [], "leave": []},
            "new": {"join": []},
        }[who]
    )
    assert sent[0]["card_answers"] == {
        "members": {"3": "ok"},
        "ministries": {"3": "ok"} if who == "new" else {},
        "household": "ok",
    }
    assert errors == []


@pytest.mark.parametrize("current", [(CHOIR, USHERS), ()], ids=["in", "none"])
@pytest.mark.parametrize("earlier", [None, "ok", "edit"])
def test_a_saved_tick_opens_ticked(page, component_origin, current, earlier):
    """At a later visit the box is ticked and the rest hidden. Unticked, the
    question has the earlier answer, if one was saved, and nothing stops: the
    form never had other choices."""
    form = three_ministries(current, unable=True)
    if earlier:
        form["card_answers"]["ministries"]["3"] = earlier
    sent, errors = open_page(page, component_origin, form, "member-3")
    option(page, "ok", "3").check()
    check_ticked(page, "in ministries", STOPS if current else "")
    choose_next(page)
    assert current_page(page) != "member-3"
    box = show(page, page.get_by_label(SERVE))
    box.uncheck()
    for value in ("ok", "edit"):
        expect(option(page, value)).to_be_checked(checked=value == earlier)
    assert facts(page, "3-ministry") == [
        ["Ministries", "Choir, Ushers" if current else NONE]
    ]
    box.check()
    check_ticked(page, "in ministries", STOPS if current else "")
    assert review(page)
    send(page)
    answers = sent[0]["answers"]
    assert answers["ministries"]["members"]["3"] == {
        "join": [],
        "leave": list(current),
    }
    assert answers["service"]["members"]["3"] == {"cannot_serve": True}
    assert sent[0]["card_answers"]["ministries"] == {}
    assert errors == []


@pytest.mark.parametrize("ending", ["ticked", "joining"])
def test_a_saved_tick_opens_ticked_for_a_new_member(page, component_origin, ending):
    """The same for a person an earlier response added. Unticked, their choices
    open with nothing joined, and a join made then is kept and sent."""
    form = three_ministries()
    added = deepcopy(form["members"][0])
    added.update(id=ADDED, relationship="Proposed household member")
    for field in added["fields"]:
        if field["name"] == "first_name":
            field["value"] = "New"
    form["proposed_members"] = [added]
    form["ministries"]["proposed_members"] = {ADDED: {"join": []}}
    form["service"]["proposed_members"] = {ADDED: {"cannot_serve": True}}
    sent, errors = open_page(page, component_origin, form, "member-" + ADDED)
    check_ticked(page, "new")
    choose_next(page)
    assert current_page(page) != "member-" + ADDED
    box = show(page, page.get_by_label(box_words("new")))
    box.uncheck()
    expect(box).to_have_accessible_description("")
    expect(shown(page).locator(".ministry-joining")).to_be_hidden()
    shown(page).get_by_text("Join a ministry", exact=True).click()
    expect(join(page)).not_to_be_checked()
    join(page).check()
    box.check()
    check_ticked(page, "new")
    if ending == "joining":
        box.uncheck()
        expect(shown(page).locator(".ministry-joining")).to_contain_text("Food pantry")
    assert review(page)
    send(page)
    answers = sent[0]["answers"]
    joined = ending == "joining"
    assert answers["ministries"]["proposed_members"] == {
        ADDED: {"join": [PANTRY] if joined else []}
    }
    assert answers["service"]["proposed_members"] == {
        ADDED: {"cannot_serve": not joined}
    }
    assert errors == []


@pytest.mark.parametrize("way", ["next", "review"])
@pytest.mark.parametrize("who", ["in ministries", "in none", "not now", "new"])
def test_a_tick_outlasts_leaving_the_page(page, component_origin, who, way):
    """Next and Back only hide and show the page; Review and Back to edit draw
    it again. Either way the box is still ticked, and unticking brings back the
    Family's own answer, stops and joins, also those Not now set aside."""
    person = "in none" if who == "not now" else who
    _, errors, _ = open_person(page, component_origin, person)
    if who == "not now":
        option(page, "ok").check()
    the_box(page).check()
    here = current_page(page)
    if way == "next":
        choose_next(page)
        assert current_page(page) != here
        page.get_by_role("button", name="Back", exact=True).click()
    else:
        assert review(page)
        page.get_by_role("button", name="Back to edit").click()
        show(page, page.get_by_label(box_words(who)))
    assert current_page(page) == here
    check_ticked(page, person, STOPS if who == "in ministries" else "")
    the_box(page).uncheck()
    if who == "not now":
        expect(option(page, "ok")).to_be_checked()
        assert facts(page, "3-ministry") == [["Ministries", NONE]]
        option(page, "edit").check()
        expect(join(page)).to_be_checked()
    check_open(page, person)
    assert errors == []


@pytest.mark.parametrize("who", ["in ministries", "in none"])
def test_a_tick_outlasts_a_household_answer(page, component_origin, who):
    """Has moved out takes the Ministry card away. Once the person lives here
    again, the box is still ticked, and unticking brings the choices back."""
    _, errors, _ = open_person(page, component_origin, who)
    the_box(page).check()
    household(page, "moved_household")
    expect(page.get_by_label(SERVE)).to_have_count(0)
    household(page, "current")
    check_ticked(page, who, STOPS if who == "in ministries" else "")
    the_box(page).uncheck()
    check_open(page, who)
    assert errors == []


@pytest.mark.parametrize("current", [(CHOIR, USHERS), ()], ids=["in", "none"])
@pytest.mark.parametrize("saved", [False, True])
def test_back_as_it_was_nothing_is_unsent(page, component_origin, current, saved):
    """With the box as the form opened it, Sign out doesn't ask about changes
    to discard; with the other answer it does."""
    form = three_ministries(current, unable=saved)
    # Family information's card starts answered: one answered on the way here
    # would be unsubmitted work of its own (#3733).
    form["card_answers"]["household"] = "ok"
    _, errors = open_page(page, component_origin, form, "member-3")
    page.route("**/family/logout", lambda route: route.fulfill(body="Signed out"))
    leave = page.get_by_role("button", name="Cancel and sign out")
    the_box(page).set_checked(not saved)
    leave.click()
    page.locator("#family-dialog [data-dialog-no]").click()
    the_box(page).set_checked(saved)
    leave.click()
    expect(page.locator("body")).to_have_text("Signed out")
    assert errors == []


@pytest.mark.parametrize("ending", ["ticked", "not now", "joining"])
def test_not_now_then_the_box(page, component_origin, ending):
    """A join Not now set aside stays aside through a tick and an untick, and
    Join a ministry still brings it back (#3090). The box shows before either
    answer, so Not now opens nothing."""
    sent, errors = open_page(page, component_origin, three_ministries(), "member-3")
    option(page, "ok", "3").check()
    expect(the_box(page)).to_be_visible()
    option(page, "edit").check()
    join(page).check()
    option(page, "ok").check()
    expect(shown(page).locator(".ministry-panel")).to_be_hidden()
    expect(the_box(page)).to_be_visible()
    for _ in range(2):
        the_box(page).check()
        check_ticked(page, "in none")
        the_box(page).uncheck()
        expect(option(page, "ok")).to_be_checked()
        assert facts(page, "3-ministry") == [["Ministries", NONE]]
        expect(shown(page).locator(".ministry-panel")).to_be_hidden()
    if ending == "ticked":
        the_box(page).check()
    if ending == "joining":
        option(page, "edit").check()
        expect(join(page)).to_be_checked()
        # Ticked and unticked under Join a ministry, the join is still ticked.
        the_box(page).check()
        the_box(page).uncheck()
        expect(join(page)).to_be_checked()
    assert review(page)
    joining = page.locator(".review-box").get_by_text("Joining ministry")
    expect(joining).to_have_count(1 if ending == "joining" else 0)
    send(page)
    answers = sent[0]["answers"]
    assert answers["ministries"]["members"]["3"] == {
        "join": [PANTRY] if ending == "joining" else [],
        "leave": [],
    }
    assert answers["service"]["members"]["3"]["cannot_serve"] is (ending == "ticked")
    assert (
        sent[0]["card_answers"]["ministries"]
        == {
            "ticked": {},
            "not now": {"3": "ok"},
            "joining": {"3": "edit"},
        }[ending]
    )
    assert errors == []


def accepted(payload):
    """Whether the server would take this Member's Ministry answers.

    responses/service.py refuses a join beside "cannot participate"; a Not now
    card with a join is the form's own rule (the card denies it).
    """
    answers = payload["answers"]
    chosen = answers["ministries"]["members"]["3"]["join"]
    unable = answers["service"]["members"]["3"]["cannot_serve"]
    answer = payload["card_answers"]["ministries"].get("3")
    return not (chosen and (unable or answer == "ok")) and not (unable and answer)


# Walks that tick the box after Not now took a join back, and untick it, which
# the test checks. Seed 0 ends under Not now; 1 and 10 end with the join wanted.
@pytest.mark.parametrize("seed", [0, 1, 10])
def test_no_click_order_sends_a_refused_join(page, component_origin, seed):
    """A seeded random walk over the box, the card's two answers and Food
    pantry (#3090 review): what shows is always the Family's last choice of
    each, and what is sent is always accepted."""
    walk = random.Random(seed)
    sent, errors = open_page(page, component_origin, three_ministries(), "member-3")
    option(page, "ok", "3").check()
    option(page, "ok").check()
    unable, answer, wanted, steps = False, "ok", False, []
    unticked_over_a_kept_join = False
    for _ in range(16):
        controls = ["box"]
        if not unable:
            controls += ["ok", "edit"] + ["pantry"] * (answer == "edit")
        step = walk.choice(controls)
        steps.append(step)
        if step == "box":
            unable = not unable
            the_box(page).set_checked(unable)
            if not unable and wanted and answer == "ok":
                unticked_over_a_kept_join = True
        elif step == "pantry":
            wanted = not wanted
            join(page).set_checked(wanted)
        else:
            answer = step
            option(page, step).check()
        if unable:
            check_ticked(page, "in none")
            continue
        expect(option(page, answer)).to_be_checked()
        terms = [term for term, _ in facts(page, "3-ministry")]
        # The facts are drawn when the list closes or the page is redrawn, so
        # over an open list they may still name a join just unticked.
        assert "Joining" not in terms or answer == "edit", steps
        if answer == "edit":
            expect(join(page)).to_be_checked(checked=wanted)
    assert unticked_over_a_kept_join, steps
    assert review(page), steps
    send(page)
    assert accepted(sent[0]), (steps, sent[0])
    chosen = sent[0]["answers"]["ministries"]["members"]["3"]["join"]
    expected = [PANTRY] if wanted and answer == "edit" and not unable else []
    assert chosen == expected, steps
    assert errors == []


@pytest.mark.parametrize("path", ["ministries.members.3", "service.members.3"])
def test_a_refusal_never_opens_what_the_tick_hides(page, component_origin, path):
    """The box is in view, the answer under it is left alone, and unticking
    still brings the Family's own answer back."""
    reply = {"error": "validation", "fields": {path: "Review this person."}}
    _, errors = open_page(
        page,
        component_origin,
        three_ministries((CHOIR, USHERS)),
        "member-3",
        submit=lambda route: route.fulfill(status=422, json=reply),
    )
    option(page, "ok").check()
    the_box(page).check()
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#member-section-3-error")).to_have_text("Review this person.")
    check_ticked(page, "in ministries", STOPS)
    the_box(page).uncheck()
    expect(option(page, "ok")).to_be_checked()
    assert errors == []


@WIDTHS
def test_cannot_participate_names_the_person(page, component_origin, axe_source, width):
    """The box names the person, with the first name as it is typed; Review
    says it short, under their name."""
    form = service_form()
    form["service"]["members"]["3"]["cannot_serve"] = True
    form["cannot_attend"] = True
    _, errors = open_page(page, component_origin, form, "member-3", width=width)
    option(page, "edit", "3").check()
    expect(page.get_by_label(SERVE, exact=True)).to_be_checked()
    long = "Maximilianaconstantinopolitana" * 3
    page.locator("#member-3-first_name").fill(long)
    expect(page.get_by_label(SERVE.replace("Alex", long), exact=True)).to_be_checked()
    clean(page, axe_source)
    page.locator("#member-3-first_name").fill("Sam")
    sentence = SERVE.replace("Alex", "Sam")
    expect(page.get_by_label(sentence, exact=True)).to_be_checked()
    assert review(page)
    person = page.locator(".review-panel", has_text="Sam Sample")
    expect(person.locator(".review-box dd")).to_contain_text([UNABLE])
    clean(page, axe_source)
    assert errors == []


def test_cannot_participate_without_a_first_name(page, component_origin):
    """A ministry-only form has the whole name, a person being added none yet."""
    form = ministry_form(census=False)
    form["service"] = {
        "talent_options": [],
        "members": {"3": {"cannot_serve": False}},
        "proposed_members": {},
    }
    _, errors = open_page(page, component_origin, form, "member-3")
    expect(page.get_by_label(SERVE.replace("Alex", "Alex Example"))).to_be_visible()
    page.unroute("**/family/form")
    prepare(page, component_origin, form=service_form())
    show(
        page,
        page.get_by_role("button", name="Add a household member", include_hidden=True),
    ).click()
    expect(
        shown(page).get_by_label(SERVE.replace("Alex", "this person"))
    ).to_be_visible()
    expect(shown(page).get_by_text(NONE + ".", exact=True)).to_be_visible()
    expect(shown(page).locator(".ministry-join > summary")).to_have_text(
        "Join a ministry"
    )
    shown(page).get_by_label("First name (required)").fill("Robin")
    expect(shown(page).get_by_label(SERVE.replace("Alex", "Robin"))).to_be_visible()
    painted(page)
    assert errors == []
