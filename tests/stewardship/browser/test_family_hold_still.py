"""Choices that redraw the Family form leave the page where it was (#3255).

A refreshed form can ask which of two answers to keep, or ask the Family to
drop one that no longer applies. Settling such a question redraws the form,
and the question goes. What is above it must not move on the screen
(UI-R-011), and focus goes to what took its place, or to the heading it stood
under, never to the top of the page.
"""

from copy import deepcopy

import pytest

from ..test_financial_answers import CHECK, OTHER
from .test_family_financial import final_submit, financial_form
from .test_family_ministry import begin, ministry_form
from .test_family_response import (
    current_page,
    expect,
    form_payload,
    household,
    member_field,
    show,
)
from .waits import focused, painted, past_double_click, same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

ADDED = "7f000000-0000-4000-8000-000000000001"
ASKED = '[data-conflict="members.3.request"]'
ASKED_ADDED = f'[data-conflict="proposed_members.{ADDED}"]'
ANNUAL = "#financial-annual_pledge"
OTHER_WAY = f"#financial-option-{OTHER}"
SHARES = ".share-group"
USE_ZERO = '[data-conflict="financial.annual_pledge"] input >> nth=1'
# Enough parish text that every page scrolls, on a laptop too.
LONG = "<p>Thank you for your generosity.</p>" * 30


def refreshed(page, origin, form, fresh, edit):
    """Open ``form``, make the Family's ``edit``, and Submit into a refusal
    that brings ``fresh``, so the form asks what to do with the edit."""
    for shown in (form, fresh):
        for name in ("welcome", "member_census", "ministry", "financial"):
            shown["content"][name] = LONG
    begin(
        page,
        origin,
        form,
        lambda route: route.fulfill(
            status=409, json={"error": "review_required", "form": fresh}
        ),
    )
    edit()
    final_submit(page)


def household_questions(page, origin, *, member):
    """Another response changed the person this tab added and, with
    ``member``, the household answer this tab changed too."""
    form = form_payload()
    person = {
        "id": ADDED,
        "fields": [
            {**field, "value": member_field(form, field["name"])["value"]}
            for field in form["new_member_fields"]
        ],
    }
    form["proposed_members"] = [person]
    fresh = deepcopy(form)
    if member:
        fresh["members"][0]["request"] = {"moved_household": True, "confirmed": True}
    for field in fresh["proposed_members"][0]["fields"]:
        if field["name"] == "first_name":
            field["value"] = "Theirs"

    def edit():
        """Change both answers the other response changed."""
        if member:
            household(page, "deceased_status")
        show(page, page.locator(f"#member-{ADDED}-first_name")).fill("Mine")

    refreshed(page, origin, form, fresh, edit)


def ministry_question(page, origin, *, terminal):
    """A refresh took away a Ministry choice this tab made: the whole Member
    left the household (``terminal``), or one Ministry left the list."""
    form = ministry_form()
    fresh = deepcopy(form)
    if terminal:
        fresh["members"][0]["request"] = {"moved_household": True, "confirmed": True}
    else:
        fresh["ministries"]["options"] = [{"id": 4, "name": "Choir"}]

    def edit():
        """Join a Ministry."""
        show(page, page.get_by_text("Join more ministries", exact=True)).click()
        page.get_by_role("checkbox", name="Food pantry", exact=True).check()

    refreshed(page, origin, form, fresh, edit)


def pledge_question(page, origin, changed):
    """This tab pledged by another way, with a note; meanwhile ``changed``."""
    form = financial_form()
    form["financial"]["answers"] = {
        "annual_pledge": "12.00",
        "frequency": "annual",
        "shares": {},
    }
    fresh = deepcopy(form)
    if changed == "share":
        fresh["financial"]["answers"]["shares"] = {OTHER: "Their note"}
    elif changed == "note":
        fresh["financial"]["options"][1]["free_text"] = False
    elif changed == "method":
        fresh["financial"]["options"] = fresh["financial"]["options"][:1]
    elif changed == "both methods":
        fresh["financial"]["options"] = []
    elif changed == "pledge and note":
        fresh["financial"]["options"][1]["free_text"] = False
        fresh["financial"]["answers"]["annual_pledge"] = "0.00"
        fresh["financial"]["answers"]["frequency"] = ""

    def edit():
        """Pledge 25.00 by another way, with a note (and by check)."""
        show(page, page.locator(ANNUAL)).fill("25.00")
        if changed == "both methods":
            page.locator(f"#financial-option-{CHECK}").check()
        page.locator(OTHER_WAY).check()
        page.get_by_label("Details for I will share another way").fill("My note")

    refreshed(page, origin, form, fresh, edit)


# Per choice: how the form comes to ask, the control used by pointer and by
# keyboard, what must stay where it is, what has focus after, and what is gone.
CHOICES = {
    "household, another question left": (
        lambda page, origin: household_questions(page, origin, member=True),
        (f"{ASKED} button >> nth=0", f"{ASKED} button >> nth=1"),
        ".welcome-panel",
        ASKED_ADDED,
        ASKED,
    ),
    "household, the last question": (
        lambda page, origin: household_questions(page, origin, member=False),
        (f"{ASKED_ADDED} button >> nth=0", f"{ASKED_ADDED} button >> nth=1"),
        ".welcome-panel",
        "#page-intro-title",
        ASKED_ADDED,
    ),
    "Ministry edits of a Member who left": (
        lambda page, origin: ministry_question(page, origin, terminal=True),
        ("text=Discard unavailable Ministry edits",) * 2,
        "#member-3-household-panel",
        "#page-member-3-title",
        '[data-conflict="ministries.members.3"]',
    ),
    "Ministry choices no longer offered": (
        lambda page, origin: ministry_question(page, origin, terminal=False),
        ("text=Discard unavailable choices and use the current list",) * 2,
        ".ministry-row",
        ".ministry-panel > h2",
        '[data-conflict="ministries.members.3"]',
    ),
    "share method changed elsewhere": (
        lambda page, origin: pledge_question(page, origin, "share"),
        ("text=Keep my edit: My note", "text=Use the updated response: Their note"),
        f"{SHARES} > legend",
        OTHER_WAY,
        f'[data-conflict="financial.shares.{OTHER}"]',
    ),
    "old note discarded": (
        lambda page, origin: pledge_question(page, origin, "note"),
        (f"#financial-discard-{OTHER}",) * 2,
        OTHER_WAY,
        OTHER_WAY,
        f"#financial-discard-{OTHER}",
    ),
    "method with an old note unticked": (
        lambda page, origin: pledge_question(page, origin, "note"),
        (OTHER_WAY,) * 2,
        OTHER_WAY,
        OTHER_WAY,
        f"#financial-discard-{OTHER}",
    ),
    "unavailable method removed": (
        lambda page, origin: pledge_question(page, origin, "method"),
        (f"#financial-removed-{OTHER}",) * 2,
        f"#financial-option-{CHECK}",
        SHARES,
        f"#financial-removed-{OTHER}",
    ),
    "unavailable method removed, another left": (
        lambda page, origin: pledge_question(page, origin, "both methods"),
        (f"#financial-removed-{CHECK}",) * 2,
        f"{SHARES} > legend",
        f"#financial-removed-{OTHER}",
        f"#financial-removed-{CHECK}",
    ),
    "zero pledge over a changed method": (
        lambda page, origin: pledge_question(page, origin, "share"),
        (ANNUAL,) * 2,
        ANNUAL,
        ANNUAL,
        f'[data-conflict="financial.shares.{OTHER}"]',
    ),
    "zero pledge over an old note": (
        lambda page, origin: pledge_question(page, origin, "note"),
        (ANNUAL,) * 2,
        ANNUAL,
        ANNUAL,
        f"#financial-discard-{OTHER}",
    ),
    "zero pledge chosen over an old note": (
        lambda page, origin: pledge_question(page, origin, "pledge and note"),
        (USE_ZERO,) * 2,
        USE_ZERO,
        USE_ZERO,
        f"#financial-discard-{OTHER}",
    ),
}

# Whether some of the element is on the screen.
FOCUS_IN_VIEW = """e => { const box = e.getBoundingClientRect();
  return box.bottom > 0 && box.top < innerHeight; }"""


def scrolled_to(page, control):
    """Put ``control`` halfway down the window; the page is then scrolled."""
    painted(page)
    control.evaluate(
        "e => window.scrollBy(0, e.getBoundingClientRect().top - innerHeight / 2)"
    )
    painted(page)
    assert page.evaluate("scrollY") > 0, "the page is scrolled"


def use(page, control, by):
    """Use ``control`` as a Family does: a click, or a key on the focused one.

    The pledge is retyped as a zero instead. WebKit gives a clicked button or
    checkbox no focus, so the pointer's way is the real click."""
    if control.evaluate("e => e.type") == "text":
        if by == "pointer":
            control.click(click_count=3)
        else:
            control.select_text()
        page.keyboard.press("0")
    elif by == "pointer":
        box = control.bounding_box()
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    else:
        button = control.evaluate("e => e.tagName") == "BUTTON"
        page.keyboard.press("Enter" if button else "Space")


@pytest.mark.parametrize("by", ["pointer", "keyboard"])
@pytest.mark.parametrize("size", [(390, 844), (1366, 900)], ids=["phone", "laptop"])
@pytest.mark.parametrize(
    "choice", CHOICES, ids=[name.replace(" ", "-") for name in CHOICES]
)
def test_settling_a_question_leaves_the_page_in_place(
    page, component_origin, choice, size, by
):
    """#3255: the question goes, what is above it stays where it was on the
    screen, and focus is on what took its place or on the heading above it."""
    ask, controls, still, takes, gone = CHOICES[choice]
    page.set_viewport_size({"width": size[0], "height": size[1]})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    ask(page, component_origin)
    control = page.locator(controls[by == "keyboard"])
    expect(show(page, control)).to_be_visible()
    if by == "keyboard":
        control.focus()
    scrolled_to(page, control)
    place = page.locator(still).first.bounding_box()
    use(page, control, by)
    expect(page.locator(gone)).to_have_count(0)
    focused(page.locator(takes))
    painted(page)
    found = page.locator(still).first.bounding_box()
    # A window scrolls by whole pixels here, so a part of one may remain.
    assert same_place(found["y"], place["y"], tolerance=1), (found, place)
    # Focus alone says where the Family is: the note beside the buttons, a
    # live region, stays empty, and no heading takes focus on the way.
    expect(page.locator("[data-nav-error]")).to_be_hidden()
    if "title" not in takes and "h2" not in takes:
        assert page.locator(takes).evaluate(FOCUS_IN_VIEW)
    assert errors == []


@pytest.mark.parametrize("last", [False, True], ids=["page-after", "page-before"])
@pytest.mark.parametrize("by", ["pointer", "keyboard"])
def test_discarding_the_pledge_goes_on_to_the_next_page(
    page, component_origin, by, last
):
    """#3255: when the parish stopped taking pledges, dropping the pledge takes
    the whole page away. The Family goes on to the page after it, or back to
    the one before when it was the last, not to Welcome."""
    page.set_viewport_size({"width": 390, "height": 844})
    form = financial_form(census=True)
    form["additional_enabled"] = not last
    fresh = deepcopy(form)
    fresh["financial"] = None
    fresh["modules"].remove("financial")
    refreshed(
        page,
        component_origin,
        form,
        fresh,
        lambda: show(page, page.locator(ANNUAL)).fill("0"),
    )
    discard = page.get_by_role("button", name="Discard your pledge changes")
    expect(discard).to_be_visible()
    if by == "keyboard":
        discard.focus()
    painted(page)
    use(page, discard, by)
    expect(discard).to_have_count(0)
    key = "member-3" if last else "additional"
    focused(page.locator(f"#page-{key}-title"))
    painted(page)
    assert current_page(page) == key
    assert page.evaluate("scrollY") == 0


@pytest.mark.parametrize(
    ("ask", "first", "second"),
    [
        (
            lambda page, origin: household_questions(page, origin, member=True),
            f"{ASKED} button >> nth=1",
            f"{ASKED_ADDED} button >> nth=1",
        ),
        (
            lambda page, origin: pledge_question(page, origin, "both methods"),
            f"#financial-removed-{CHECK}",
            f"#financial-removed-{OTHER}",
        ),
    ],
    ids=["household", "method"],
)
def test_a_double_click_answers_one_question(
    page, component_origin, ask, first, second
):
    """#3255: the next question moves up under the pointer, so the second press
    of a double click must not answer it, unread. A later press does."""
    page.set_viewport_size({"width": 390, "height": 844})
    ask(page, component_origin)
    control = page.locator(first)
    expect(show(page, control)).to_be_visible()
    scrolled_to(page, control)
    box = control.bounding_box()
    page.mouse.dblclick(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(page.locator(first.split(" ")[0])).to_have_count(0)
    painted(page)
    expect(page.locator(second)).to_be_visible()
    assert page.locator(second).evaluate("e => !e.checked")
    # A press half a second after the choice is meant for what it lands on.
    past_double_click(page)
    page.locator(second).click()
    expect(page.locator(second)).to_have_count(0)


def test_a_held_enter_stays_on_the_page(page, component_origin):
    """#3255: Enter on a choice gives the method's checkbox focus, where Enter
    means Next. The same key, still held, must not leave the page."""
    pledge_question(page, component_origin, "share")
    choice = page.locator("text=Keep my edit: My note")
    expect(show(page, choice)).to_be_visible()
    choice.focus()
    page.keyboard.down("Enter")
    focused(page.locator(OTHER_WAY))
    page.keyboard.down("Enter")  # Playwright sends a held key's repeat.
    painted(page)
    assert current_page(page) == "financial"
    page.keyboard.up("Enter")
