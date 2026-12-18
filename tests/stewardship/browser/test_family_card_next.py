"""A Member card's status names Ministry participation before Next (#2997).

All correct and Change details used to say "Choose Next" at once, while the
Member's Ministry participation, further down the same page, still waited
for the Family. On a page with the Ministry card (#2998), or the question
that stands in its place, the census card's status line uses one fixed
wording per answer that names Ministry participation before Next. The
wordings are always true, whether or not it was answered. A
page without it keeps the old wordings, and the field-error "fix" wording
outranks both. The line is the card's one polite live region, with room
reserved for the wordings its page can show, so nothing moves (UI-R-011).
The Ministry card's own wordings are tested in test_family_ministry_card.py.
"""

from copy import deepcopy

import pytest

from .test_family_ministry import begin, ministry_form
from .test_family_response import expect, form_payload, prepare, review, show

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

OK_NEXT = "Marked correct. Choose Next to continue."
# Shortened from #2997's wording on #2998 (Administrator, 2026-12-10); the
# Change details wording mirrors it.
OK_MINISTRY = "Marked correct. Ministry participation is next, below."
EDIT_NEXT = "Change what is different below, then choose Next."
EDIT_MINISTRY = "Change details below. Ministry participation is next."
FIX = "A detail above needs a fix. Choose Change details to fix it."
# Every wording the status line reserves room for, in its order, with
# whether each copy is hidden from assistive technology and from sight.
RESERVED = """line => [...line.querySelectorAll('.card-status-size')].map((copy) => [
  copy.textContent, copy.getAttribute('aria-hidden'),
  getComputedStyle(copy).visibility,
])"""
# An element's top and bottom edges in page coordinates.
EDGES = """e => {
  const box = e.getBoundingClientRect();
  return [box.top + scrollY, box.bottom + scrollY];
}"""


def card(page, member="3"):
    """A Member's summary card."""
    return page.locator(f"#member-{member}-card")


def says(page, words, member="3"):
    """The card's status shows ``words`` in its one polite live region.

    The visible line is the live region itself, so what is announced is
    exactly what is shown; the card holds no other live region.
    """
    status = card(page, member).get_by_role("status")
    expect(status).to_have_text(words)
    expect(status).to_be_visible()
    expect(status).to_have_id(f"member-{member}-card-status")
    regions = card(page, member).locator(":is([role=status], [aria-live])")
    expect(regions).to_have_count(1)


def reserved(page, member="3"):
    """The wordings a card's status line keeps room for, checked hidden."""
    copies = card(page, member).locator(".card-status-line").evaluate(RESERVED)
    assert all(hidden == "true" and seen == "hidden" for _, hidden, seen in copies)
    return [words for words, _, _ in copies]


def panel(page):
    """The visible page's Ministry choices panel (shown or not)."""
    return page.locator("[data-page]:not([hidden]) .ministry-panel")


def ministry_card(page, member="3"):
    """A Member's Ministry card (#2998)."""
    return page.locator(f"#member-{member}-ministry-card")


def closed_only():
    """A Ministry form whose Member's only Ministries are closed.

    The server lists only the campaign's visible Ministries as current, so
    such a Member has none current, yet still gets the panel to join one.
    """
    form = ministry_form()
    form["ministries"]["members"]["3"]["current"] = []
    return form


@pytest.mark.parametrize("make", [ministry_form, closed_only])
def test_a_page_with_ministry_participation_names_it(page, component_origin, make):
    """Both answers name the panel before Next, and stay so after using it."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, make(), None)
    show(page, page.locator("#member-3-card-ok")).check()
    expect(panel(page)).to_have_count(1)
    says(page, OK_MINISTRY)
    assert reserved(page) == [OK_MINISTRY, EDIT_MINISTRY, FIX]
    page.locator("#member-3-card-edit").check()
    says(page, EDIT_MINISTRY)
    # Using the Ministry card and its choices changes nothing: the words
    # never depended on them.
    page.locator("#member-3-ministry-card-edit").check()
    joining = page.locator(".ministry-join")
    if make is ministry_form:
        joining.get_by_text("Join more ministries", exact=True).click()
    # A Member in none has the list open already (#3090).
    expect(joining).to_have_attribute("open", "")
    page.get_by_role("checkbox", name="Food pantry", exact=True).check()
    says(page, EDIT_MINISTRY)
    page.locator("#member-3-card-ok").check()
    says(page, OK_MINISTRY)
    assert errors == []


def test_a_page_without_ministry_participation_says_next(page, component_origin):
    """A page with no Ministry panel keeps the old wordings."""
    prepare(page, component_origin, form=form_payload())
    show(page, page.locator("#member-3-card-ok")).check()
    expect(panel(page)).to_have_count(0)
    says(page, OK_NEXT)
    page.locator("#member-3-card-edit").check()
    says(page, EDIT_NEXT)
    # Only the wordings this page can show keep room.
    assert reserved(page) == [OK_NEXT, EDIT_NEXT, FIX]


@pytest.mark.parametrize("make", [form_payload, ministry_form])
def test_the_fix_wording_outranks(page, component_origin, make):
    """All correct over a field's error says to fix it, panel or not."""
    prepare(page, component_origin, form=make())
    email = show(page, page.locator("#member-3-email"))
    email.fill("not-an-email")
    email.blur()
    page.locator("#member-3-card-ok").check()
    says(page, FIX)
    page.locator("#member-3-card-edit").check()
    says(page, EDIT_MINISTRY if make is ministry_form else EDIT_NEXT)


@pytest.mark.parametrize("width", [None, 320])
def test_changing_the_answer_moves_nothing(page, component_origin, width):
    """The status line keeps its height, so the panel and card stay put."""
    if width:
        page.set_viewport_size({"width": width, "height": 900})
    begin(page, component_origin, ministry_form(), None)
    show(page, page.locator("#member-3-card"))
    line = card(page).locator(".card-status-line")
    before = [line.evaluate(EDGES), card(page).evaluate(EDGES)]
    top = ministry_card(page).evaluate(EDGES)[0]
    page.locator("#member-3-card-ok").check()
    says(page, OK_MINISTRY)
    assert ministry_card(page).evaluate(EDGES)[0] == pytest.approx(top, abs=0.75)
    # Change details opens the details below the card (by design), but the
    # card itself, and so its status line, keep their place and size.
    for answer, words in [("edit", EDIT_MINISTRY), ("ok", OK_MINISTRY)]:
        page.locator(f"#member-3-card-{answer}").check()
        says(page, words)
        after = [line.evaluate(EDGES), card(page).evaluate(EDGES)]
        assert after == [pytest.approx(edges, abs=0.75) for edges in before]
    assert ministry_card(page).evaluate(EDGES)[0] == pytest.approx(top, abs=0.75)
    # The page has no horizontal overflow, even at 320px.
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


def test_each_member_card_follows_its_own_page(page, component_origin):
    """Two Members: one page with the panel, one without, each worded alone."""
    form = ministry_form()
    second = deepcopy(form["members"][0])
    second["id"] = "4"
    form["members"].append(second)
    begin(page, component_origin, form, None)
    show(page, page.locator("#member-3-card-ok")).check()
    says(page, OK_MINISTRY)
    show(page, page.locator("#member-4-card-ok")).check()
    expect(panel(page)).to_have_count(0)
    expect(ministry_card(page, member="4")).to_have_count(0)
    says(page, OK_NEXT, member="4")
    assert reserved(page, member="4") == [OK_NEXT, EDIT_NEXT, FIX]
    page.locator("#member-4-card-edit").check()
    says(page, EDIT_NEXT, member="4")
    # The first Member's card kept its own answer and words.
    show(page, page.locator("#member-3-card"))
    expect(page.locator("#member-3-card-ok")).to_be_checked()
    says(page, OK_MINISTRY)
    assert reserved(page) == [OK_MINISTRY, EDIT_MINISTRY, FIX]


def test_an_unavailable_ministry_question_is_named_too(page, component_origin):
    """A refresh that took the Member off the list leaves a question to answer.

    The question stands where the panel was, and Next stops on it, so the
    card still names Ministry participation; once it is answered the page
    is redrawn without either, and says Next.
    """
    fresh = ministry_form()
    fresh["ministries"]["members"] = {}
    prepare(
        page,
        component_origin,
        form=ministry_form(),
        submit=lambda route: route.fulfill(
            status=409, json={"error": "review_required", "form": fresh}
        ),
    )
    show(page, page.locator("#member-3-card-ok")).check()
    show(
        page,
        page.get_by_role("group", name="Choir", include_hidden=True).get_by_label(
            "Stop"
        ),
    ).check()
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    discard = page.get_by_role("button", name="Discard unavailable Ministry edits")
    show(page, discard)
    expect(page.locator("#member-3-card-ok")).to_be_checked()
    says(page, OK_MINISTRY)
    assert reserved(page) == [OK_MINISTRY, EDIT_MINISTRY, FIX]
    # That Member has no Ministry card while the question stands.
    expect(ministry_card(page)).to_have_count(0)
    discard.click()
    expect(discard).to_have_count(0)
    expect(panel(page)).to_have_count(0)
    says(page, OK_NEXT)
    assert reserved(page) == [OK_NEXT, EDIT_NEXT, FIX]
