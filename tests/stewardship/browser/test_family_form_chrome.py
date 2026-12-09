"""The Family form's chrome, fields and dialogs on the family layer (#2648).

The header names the parish and the campaign; a quiet context line names the
Family and the step; the step bar follows; each page's subject is its one h1;
Next is the filled, primary button; parish headings never outrank the h1;
and the form asks in a native <dialog>, never window.confirm.
"""

from copy import deepcopy

import pytest

from ..census_factory import address
from .test_family_ministry import begin
from .test_family_pages import AXE, next_page, paged_form
from .test_family_response import (
    answer,
    expect,
    form_payload,
    household,
    prepare,
    review,
    show,
)
from .test_member_census import start
from .test_member_requests import fill_new

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Every stylesheet and script the page loaded, by file name.
LOADED = """() => [...document.querySelectorAll('link[rel=stylesheet], script[src]')]
  .map(e => (e.href || e.src).split('/').pop())"""
ACCENT = "rgb(17, 94, 86)"


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_the_chrome_is_the_family_layers(page, component_origin, axe_source, width):
    """Header, context line, step bar, h1 and the bar's primary Next."""
    page.set_viewport_size({"width": width, "height": 800})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, paged_form(), None)
    loaded = page.evaluate(LOADED)
    assert "parishkit.css" in loaded and "stewardship-family-form.css" in loaded
    assert not [name for name in loaded if name.startswith("ui-v1")]
    expect(page.locator(".fam-header .fam-campaign")).to_be_visible()
    context = page.locator(".fam-context")
    expect(context).to_contain_text("The Squyres Family · Step 1 of")
    next_page(page)
    expect(page.get_by_role("heading", level=1)).to_have_text("Family information")
    expect(page.get_by_role("heading", level=1)).to_be_focused()
    # The context line comes before the step bar, the bar before the h1.
    order = page.evaluate(
        """() => ['.fam-context', '.family-track',
          '[data-page]:not([hidden]) h1'].map(s =>
          document.querySelector(s).getBoundingClientRect().top)"""
    )
    assert order == sorted(order)
    # The current step is a taller bar than a done one: a shape, not a colour.
    heights = page.evaluate(
        """() => ['.family-track-done', '.family-track-current'].map(s =>
          parseFloat(getComputedStyle(document.querySelector(s), '::before').height))"""
    )
    assert heights[1] > heights[0]
    nav = page.locator(".family-nav")
    page.mouse.move(0, 0)
    next_button = nav.get_by_role("button", name="Next", exact=True)
    expect(next_button).to_have_css("background-color", ACCENT)
    expect(nav.get_by_role("button", name="Back", exact=True)).not_to_have_css(
        "background-color", ACCENT
    )
    # One line at any width; the page never scrolls sideways.
    boxes = [
        nav.get_by_role("button", name=name, exact=True).bounding_box()
        for name in ("Back", "Cancel and sign out", "Next")
    ]
    assert max(box["y"] for box in boxes) - min(box["y"] for box in boxes) < 2
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    assert errors == []


def test_parish_headings_never_outrank_the_page_heading(page, component_origin):
    """The highest becomes an h2; the rest keep their order beneath it.

    The same holds for the parish's Thank-you text after Submit.
    """
    form = paged_form()
    form["content"]["welcome"] = "<h1>Welcome home</h1><h3>Why</h3><p>Hello.</p>"
    form["content"]["thank_you"] = (
        "<h1>Thanks from us</h1><h2>Coming up</h2><p>Bye.</p>"
    )
    begin(
        page,
        component_origin,
        form,
        lambda route: route.fulfill(json={"accepted": True}),
    )
    intro = page.locator('[data-page="intro"]')
    expect(intro.get_by_role("heading", name="Welcome home", level=2)).to_be_visible()
    expect(intro.get_by_role("heading", name="Why", level=4)).to_be_visible()
    # The page's own h1 stays, for screen readers and focus.
    expect(page.get_by_role("heading", level=1)).to_have_count(1)
    expect(page.get_by_role("heading", level=1)).to_have_text("Welcome")
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Thank you!")
    expect(page.get_by_role("heading", level=1)).to_have_count(1)
    flow = page.locator("#family-flow")
    expect(flow.get_by_role("heading", name="Thanks from us", level=2)).to_be_visible()
    expect(flow.get_by_role("heading", name="Coming up", level=3)).to_be_visible()


def test_an_open_question_closes_when_the_session_ends(page, component_origin):
    """The dialog never sits over the session-ended notice (#2648).

    It closes unanswered, changing nothing, and nothing throws; the notice's
    Sign in again link can be reached and the screen keeps one h1.
    """
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, paged_form(), None)
    household(page, "moved_household")
    dialog = page.locator("#family-dialog")
    expect(dialog).to_be_visible()
    page.clock.fast_forward(3_700_000)
    expect(page.locator("#session-expired")).to_be_visible()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", level=1)).to_have_count(1)
    link = page.get_by_role("link", name="Sign in again")
    expect(link).to_be_visible()
    # Nothing covers the link and the page is not inert behind a modal.
    link.click(trial=True)
    link.focus()
    expect(link).to_be_focused()
    assert errors == []


def test_cancel_with_changes_asks_in_a_dialog(page, component_origin):
    """Keep working is the safe answer, first focused; Escape is the same."""
    begin(page, component_origin, paged_form(), None)
    show(page, page.get_by_label("First name (required)")).fill("Changed")
    cancel = page.locator(".family-nav").get_by_role(
        "button", name="Cancel and sign out"
    )
    cancel.click()
    dialog = page.get_by_role("dialog", name="Discard your unsubmitted changes")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Keep working")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(cancel).to_be_focused()
    expect(page.get_by_label("First name (required)")).to_have_value("Changed")
    cancel.click()
    answer(page, yes=False)
    expect(cancel).to_be_focused()
    page.route("**/family/logout", lambda route: route.fulfill(body="Signed out"))
    cancel.click()
    answer(page)
    expect(page.locator("body")).to_have_text("Signed out")


def test_a_household_change_asks_and_escape_keeps_the_status(page, component_origin):
    """The earlier answer comes back, with focus, when not confirmed (#2668)."""
    begin(page, component_origin, paged_form(), None)
    current = show(page, page.locator("#member-3-confirmed-current"))
    household(page, "moved_household")
    dialog = page.get_by_role("dialog", name="Mark Alex Sample as moved out?")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("The parish office reviews the change")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(current).to_be_checked()
    expect(current).to_be_focused()
    household(page, "moved_household")
    answer(page)
    expect(page.locator("#member-3-confirmed-moved_household")).to_be_checked()


def test_a_changed_value_is_marked_updated(page, component_origin):
    """The family's info badge, with its icon, on the page and on Review."""
    begin(page, component_origin, paged_form(), None)
    first = show(page, page.get_by_label("First name (required)"))
    first.fill("Changed")
    mark = page.locator(f"#{first.get_attribute('id')}-status .family-updated")
    expect(mark).to_be_visible()
    expect(mark).to_have_text("Updated from parish records")
    expect(mark.locator("svg.icon")).to_have_count(1)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    review(page)
    expect(page.locator("dd.changed .family-updated").first).to_be_visible()


def test_declining_to_remove_a_proposed_member_keeps_them(page, component_origin):
    """Keep them and Escape both keep every field the Family typed."""
    start(page, component_origin)
    identity = fill_new(page)
    first = page.locator(f"#member-{identity}-first_name")
    remove = show(
        page,
        page.get_by_role("button", name="Remove proposed member", include_hidden=True),
    )
    remove.click()
    dialog = page.get_by_role("dialog", name="Remove this proposed household member")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Keep them")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(remove).to_be_focused()
    expect(first).to_have_value("New")
    remove.click()
    answer(page, yes=False)
    expect(first).to_have_value("New")
    expect(page.locator(f"#member-{identity}-last_name")).to_have_value("Household")


def test_declining_to_restore_the_mailing_draft_keeps_the_address(
    page, component_origin
):
    """Keep it and Escape leave the displayed mailing address as it is.

    The Family copies home to mailing over a separate mailing address; a
    refresh then changes the home address, so the copy is no longer the
    same and the separate draft is offered back.
    """
    form = form_payload()
    form["household"]["fields"][0] |= {"value": address(), "available": True}
    form["household"]["fields"][1] |= {
        "value": address(line1="456 Separate Street"),
        "available": True,
    }
    fresh = deepcopy(form)
    fresh["household"]["fields"][0]["value"] = address(line1="Other home")
    prepare(
        page,
        component_origin,
        form=form,
        submit=lambda route: route.fulfill(
            status=409, json={"error": "review_required", "form": fresh}
        ),
    )
    show(page, page.get_by_label("Mailing address is the same as home address")).check()
    answer(page)
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    restore = show(
        page,
        page.get_by_role(
            "button", name="Restore separate mailing draft", include_hidden=True
        ),
    )
    line1 = page.locator("#family-mailing_address-line1")
    expect(line1).to_have_value("123 Sample Street")
    restore.click()
    answer(page, yes=False)
    expect(line1).to_have_value("123 Sample Street")
    restore.click()
    expect(page.locator("#family-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#family-dialog")).to_be_hidden()
    expect(restore).to_be_focused()
    expect(line1).to_have_value("123 Sample Street")
    # The offer was real: yes brings the separate draft back. The used button
    # leaves its room behind, so the Parish email panel below it never moves
    # up under the pointer (#2690, UI-R-011).
    below = page.locator("#family-email_opt_out-panel")
    where = "e => e.getBoundingClientRect().top + scrollY"
    before = below.evaluate(where)
    restore.click()
    answer(page)
    expect(line1).to_have_value("456 Separate Street")
    expect(restore).to_have_count(0)
    assert abs(below.evaluate(where) - before) < 1


def test_cancel_and_sign_out_is_busy_and_takes_one_press(page, component_origin):
    """The pressed button is busy, and a second press does nothing (UI-R-023)."""
    prepare(page, component_origin)
    review(page)
    page.route("**/family/logout", lambda route: route.fulfill(body="Signed out"))
    # Both presses land before the sign-out page arrives; a document listener
    # (after the form's own) sees whether each submission was let through.
    seen = page.evaluate(
        """() => {
          const prevented = [];
          document.addEventListener("submit",
            (e) => prevented.push(e.defaultPrevented));
          const button = document.querySelector("#family-cancel button");
          button.click();
          const busy = [button.getAttribute("aria-busy"),
            button.getAttribute("aria-disabled"),
            Boolean(button.querySelector(".spinner")),
            document.querySelector("#family-cancel [role=status]").textContent];
          button.click();
          return {prevented, busy};
        }"""
    )
    assert seen == {
        "prevented": [False, True],
        "busy": ["true", "true", True, "Working…"],
    }
    expect(page.locator("body")).to_have_text("Signed out")
