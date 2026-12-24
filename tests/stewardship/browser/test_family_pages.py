"""The paged Family form: navigation, per-page checks and conditional fields."""

import io
import os
import re
from pathlib import Path

import pytest
from PIL import Image

from ..test_financial_answers import CHECK
from .keyboard import tab_to_next
from .test_family_financial import financial_form
from .test_family_ministry import begin, ministry_form
from .test_family_response import (
    answer,
    answer_cards,
    expect,
    locked,
    member_field,
    review,
    show,
    unseen,
    visit_every_page,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

AXE = """async () => (await axe.run(document, {
  runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(v => v.id)"""


# The visible navigation Next's text, look and position, to compare the last
# page's Next (the form's submit) with an earlier page's.
NAV_BUTTON_LOOK = """() => {
  const button = [...document.querySelectorAll('.family-nav button')]
    .find(b => b.checkVisibility() && b.textContent === 'Next');
  const style = getComputedStyle(button), box = button.getBoundingClientRect();
  return [button.textContent, button.className, style.color,
    style.backgroundColor, style.borderColor, style.boxShadow, style.fontWeight,
    Math.round(box.width), Math.round(box.height),
    Math.round(button.parentElement.getBoundingClientRect().right - box.right)];
}"""


def nav_button_look(page):
    """The visible Next button's look (NAV_BUTTON_LOOK), with the pointer
    moved off it first: the click that opened the page leaves the pointer
    where Next is, and whether the button under it shows :hover depends on
    the engine. WebKit 27.2 (Playwright 1.65) hovers a Next that stayed in
    place but not one that replaced it there, such as the last page's
    (#2473)."""
    page.mouse.move(0, 0)
    return page.evaluate(NAV_BUTTON_LOOK)


def paged_form():
    """Every module on, with a surname and a one-person ParishSoft mailing name."""
    form = financial_form(census=True, ministry=True)
    form["family"].update(lastName="Squyres", mailingName="Jeff Squyres")
    return form


def step_text(page):
    """The "Step N of M: Title" line: the title is for screen readers only
    (the page's h1 shows it, #2648), so read its text, not its drawing."""
    return page.locator(".family-step").text_content()


def step_titles(page):
    """Each page's title, from its step-bar segment's name without its place
    and status (#3780)."""
    names = page.locator("[data-step-link]").evaluate_all(
        "rows => rows.map(row => row.textContent)"
    )
    pattern = r"Step \d+ of \d+: (.+?)(?:\. (?:Current step|Completed|Not done yet))?"
    return [re.fullmatch(pattern, name)[1] for name in names]


def expect_step(segment, name, reason=""):
    """A segment's accessible name, its tooltip (which repeats the name) and,
    for a locked step, its reason: the description, and in the tooltip."""
    expect(segment).to_have_accessible_name(name)
    expect(segment).to_have_accessible_description(reason)
    tip = f"{name}. {reason}" if reason else name
    expect(segment).to_have_attribute("data-tip", tip)


def next_page(page):
    """Select the navigation's Next button, the page's cards answered (#3319)."""
    answer_cards(page)
    page.get_by_role("button", name="Next", exact=True).click()


def capture(page, name):
    """Save a screenshot when the run asks for them (never in CI)."""
    directory = os.environ.get("FAMILY_SCREENSHOTS")
    if directory:
        engine = page.context.browser.browser_type.name
        width = page.viewport_size["width"]
        path = Path(directory) / f"{engine}-{width}-{name}.png"
        page.screenshot(path=str(path), full_page=True)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_pages_navigate_with_buttons_steps_and_browser_history(
    page, component_origin, axe_source, width
):
    """Each page is reachable forward and back; focus lands on its heading."""
    page.set_viewport_size({"width": width, "height": 900})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, paged_form(), None)
    # The Family's name leads the context line, not a heading (#2648).
    expect(page.locator(".fam-context .family-name")).to_have_text("The Squyres Family")
    titles = step_titles(page)
    assert titles[0] == "Welcome" and titles[1] == "Family information"
    assert titles[-2:] == ["Financial stewardship", "Additional information"]
    total = len(titles) + 1
    page.evaluate(axe_source)
    for index, title in enumerate(titles):
        assert step_text(page) == f"Step {index + 1} of {total}: {title}"
        # The page's subject is its one h1 (#2648).
        heading = page.get_by_role("heading", name=title, level=1)
        expect(heading).to_be_visible()
        expect(heading).to_be_focused()
        expect(page.get_by_role("heading", level=1)).to_have_count(1)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        # At the page's end the sticky button row covers nothing: axe reports a
        # control it half covers as too small a target.
        page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
        assert page.evaluate(AXE) == []
        capture(page, f"{index + 1:02d}-{title.lower().replace(' ', '-')}")
        if index == 1:
            # The household is named by the heading on every page; ParishSoft's
            # one-person mailing name is not shown anywhere.
            expect(page.get_by_text("Parish mail is addressed to")).to_have_count(0)
            expect(page.get_by_text("Jeff Squyres")).to_have_count(0)
        if title == "Financial stewardship":
            # The annual pledge is required; zero is a valid answer.
            page.get_by_label("Annual pledge in dollars").fill("0")
        if index == 1:
            # The first page with Back beside Next, like the last page.
            earlier_next = nav_button_look(page)
        if index < len(titles) - 1:
            next_page(page)
    # The last page's button is the form's submit (which checks every page
    # before Review), yet it reads and looks exactly like every earlier Next
    # (#1422): one button named Next, in the same place and style.
    last_next = page.get_by_role("button", name="Next", exact=True)
    expect(last_next).to_have_count(1)
    expect(last_next).to_have_attribute("data-page-review", "")
    expect(page.locator("[data-page-next]")).to_be_hidden()
    expect(page.get_by_text("Review response")).to_have_count(0)
    assert nav_button_look(page) == earlier_next
    page.go_back()
    assert step_text(page).endswith(titles[-2])
    page.go_forward()
    assert step_text(page).endswith(titles[-1])
    page.get_by_role("button", name="Back", exact=True).click()
    assert step_text(page).endswith(titles[-2])
    page.locator('[data-step-link="intro"]').click()
    assert step_text(page) == f"Step 1 of {total}: Welcome"
    expect(page.get_by_role("button", name="Back", exact=True)).to_be_hidden()
    # Next on the last page opens Review.
    page.locator("[data-step-link]").nth(len(titles) - 1).click()
    next_page(page)
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_be_visible()
    assert not errors


def test_next_checks_only_the_current_page(page, component_origin):
    """A missing required answer keeps the Family on that page with an error."""
    begin(page, component_origin, paged_form(), None)
    next_page(page)
    next_page(page)
    # The first name is under the Member card's Change details (#2668).
    first = show(page, page.locator('input[id$="-first_name"]').first)
    expect(first).to_be_visible()
    first.fill("")
    next_page(page)
    expect(first).to_be_focused()
    assert first.get_attribute("aria-invalid") == "true"
    assert "Family information" not in step_text(page)
    first.fill("Alex")
    next_page(page)
    expect(
        page.get_by_role("heading", name="Financial stewardship", level=1)
    ).to_be_visible()


@pytest.mark.parametrize("pledge", ["0", "0.00"])
def test_zero_pledge_hides_and_omits_frequency_and_sharing(
    page, component_origin, pledge
):
    """Nothing is required or submitted beyond the amount for a zero pledge."""
    submissions = []

    def submit(route):
        """Record the final aggregate."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    begin(page, component_origin, paged_form(), submit)
    annual = show(page, page.get_by_label("Annual pledge in dollars"))
    annual.fill("250")
    page.get_by_label("Pledge frequency").select_option("monthly")
    page.locator(f"#financial-option-{CHECK}").check()
    annual = page.get_by_label("Annual pledge in dollars")
    annual.fill(pledge)
    expect(page.get_by_label("Pledge frequency")).to_be_hidden()
    expect(page.get_by_text("How would you like to share", exact=False)).to_be_hidden()
    expect(annual).to_be_focused()
    capture(page, "financial-zero")
    review(page)
    expect(page.get_by_text("No share methods selected.")).to_have_count(0)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    financial = submissions[0]["financial"]
    assert financial["frequency"] == "" and financial["shares"] == {}


def test_positive_pledge_requires_frequency_and_a_share_method(page, component_origin):
    """Both conditional fields appear, are required, and are re-cleared at zero."""
    submissions = []

    def submit(route):
        """Record the final aggregate."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    begin(page, component_origin, paged_form(), submit)
    # Next checks each page it leaves, so go through every page with a valid
    # pledge first; the incomplete answers are then left for Review to catch.
    annual = show(page, page.get_by_label("Annual pledge in dollars"))
    annual.fill("0")
    visit_every_page(page)
    annual = show(page, page.get_by_label("Annual pledge in dollars"))
    annual.fill("1200")
    frequency = page.get_by_label("Pledge frequency (required)")
    expect(frequency).to_be_visible()
    frequency.select_option("")
    for box in page.locator('input[id^="financial-option-"]').all():
        box.uncheck()
    capture(page, "financial-positive")
    review(page)
    # By id: the words are also in the line's invisible size copy.
    frequency_error = page.locator("#financial-frequency-hint")
    expect(frequency_error).to_be_visible()
    expect(frequency_error).to_have_text("Select how often you will give.")
    frequency = page.get_by_label("Pledge frequency (required)")
    frequency.select_option("monthly")
    review(page)
    shares_error = page.locator("#financial-shares-error")
    expect(shares_error).to_be_visible()
    expect(shares_error).to_have_text("Choose at least one way to share your pledge.")
    assert not submissions
    page.locator(f"#financial-option-{CHECK}").check()
    # A zero pledge clears the hidden answers; they do not come back.
    page.get_by_label("Annual pledge in dollars").fill("0")
    page.get_by_label("Annual pledge in dollars").fill("1200")
    expect(page.get_by_label("Pledge frequency (required)")).to_have_value("")
    expect(page.locator(f"#financial-option-{CHECK}")).not_to_be_checked()
    page.get_by_label("Pledge frequency (required)").select_option("annual")
    page.locator(f"#financial-option-{CHECK}").check()
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    financial = submissions[0]["financial"]
    assert financial["frequency"] == "annual" and financial["shares"] == {CHECK: ""}


def test_ministry_rows_state_each_choice_once(page, component_origin):
    """Continuing in a ministry is the default; stop and join read plainly."""
    submissions = []

    def submit(route):
        """Record the final aggregate."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    begin(page, component_origin, paged_form(), submit)
    choir = show(page, page.get_by_role("group", name="Choir", include_hidden=True))
    expect(choir.get_by_label("Continue")).to_be_checked()
    body = page.locator("main").inner_text()
    assert "These are requests" not in body and "wishes to stop" not in body
    choir.get_by_label("Stop").check()
    page.get_by_text("Join more ministries", exact=True).click()
    page.get_by_role("checkbox", name="Food pantry", exact=True).check()
    expect(
        page.locator(".ministry-joining li", has_text="Food pantry").first
    ).to_be_visible()
    capture(page, "member-ministries")
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    review(page)
    # Stopping and joining are in the Member's box, one ministry per line.
    box = page.locator(".review-box", has_text="Stopping ministry")
    expect(box.locator("dd")).to_have_text(["Choir", "Food pantry"])
    expect(box).to_be_visible()
    assert "may follow up" not in page.locator("main").inner_text()
    capture(page, "review")
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert submissions[0]["ministries"]["members"] == {"3": {"join": [9], "leave": [4]}}


def test_new_member_page_title_follows_the_typed_name(page, component_origin):
    """A proposed person's page stops saying "Household member" as names are typed."""
    begin(page, component_origin, paged_form(), None)
    add = show(
        page,
        page.get_by_role("button", name="Add a household member", include_hidden=True),
    )
    add.click()
    first = page.locator('input[id$="-first_name"]:focus')
    expect(first).to_be_visible()
    first.fill("Jamie")
    key = first.evaluate("e => e.closest('[data-page]').dataset.page")
    expect(page.get_by_role("heading", name="Jamie", level=1)).to_be_visible()
    assert step_text(page).endswith(": Jamie")
    link = page.locator(f'[data-step-link="{key}"]')
    # Its segment's name and tooltip follow, keeping their place and status
    # (#3780); "$&" is typed text like any other.
    expect_step(link, f"{step_text(page)}. Current step")
    first.fill("Jamie $&")
    assert step_text(page).endswith(": Jamie $&")
    expect_step(link, f"{step_text(page)}. Current step")


def test_new_member_submits_every_field_including_blank_phones(page, component_origin):
    """A new person has no stored phone, so blank phones are sent as empty text."""
    from .test_member_requests import fill_new

    submissions = []

    def submit(route):
        """Record the final aggregate."""
        submissions.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    form = paged_form()
    begin(page, component_origin, form, submit)
    identifier = fill_new(page)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    added = submissions[0]["proposed_members"][identifier]
    assert set(added) == {field["name"] for field in form["new_member_fields"]}
    for name in ("home_phone", "mobile_phone", "work_phone"):
        assert added[name] == ""


def test_enter_in_a_field_moves_to_the_next_page_not_review(page, component_origin):
    """A phone keyboard's Go must not skip every remaining page."""
    begin(page, component_origin, paged_form(), None)
    next_page(page)
    next_page(page)
    first = show(page, page.locator('input[id$="-first_name"]').first)
    answer_cards(page)
    first.press("Enter")
    expect(
        page.get_by_role("heading", name="Financial stewardship", level=1)
    ).to_be_visible()
    assert page.get_by_role("button", name="Submit to Sample Parish").count() == 0


def test_enter_on_the_last_page_opens_review(page, component_origin):
    """Enter in a field of the last page still submits the form to Review.

    The last page's Next is the form's submit button, drawn in the button row
    outside the form and joined to it by its id (#2063), so it must still be
    the form's default button for Enter (a phone keyboard's Go).
    """
    form = paged_form()
    form["additional_enabled"] = False
    begin(page, component_origin, form, None)
    assert visit_every_page(page)
    expect(
        page.get_by_role("heading", name="Financial stewardship", level=1)
    ).to_be_visible()
    pledge = page.get_by_label("Annual pledge in dollars")
    pledge.fill("0")
    pledge.press("Enter")
    expect(page.get_by_role("button", name="Back to edit")).to_be_visible()


LOCKED = "Not available yet. Use Next to continue."


def test_step_bar_names_each_step_and_never_jumps_ahead(page, component_origin):
    """One segment per step plus Review; tooltips on focus; no jumping ahead (#330)."""
    page.set_viewport_size({"width": 390, "height": 900})
    begin(page, component_origin, paged_form(), None)
    segments = page.locator(".family-track button")
    # The step bar is built by script; wait for it before counting titles,
    # or a fast read sees none and expects a one-segment bar.
    expect(page.locator('[data-step-link="intro"]')).to_be_attached()
    titles = step_titles(page)
    total = len(titles) + 1
    expect(segments).to_have_count(total)
    expect(page.locator(".family-steps")).to_have_count(0)
    first = page.locator('[data-step-link="intro"]')
    expect(first).to_have_attribute("aria-current", "step")
    expect_step(first, f"Step 1 of {total}: Welcome. Current step")
    assert not locked(first)
    # Every later step, and Review, is not available yet: announced as
    # unavailable, with a tooltip saying to use Next.
    review_segment = page.locator("[data-step-review]")
    second = page.locator('[data-step-link="household"]')
    third = page.locator("[data-step-link]").nth(2)
    for segment, name in (
        (second, f"Step 2 of {total}: Family information"),
        (third, f"Step 3 of {total}: {titles[2]}"),
        (review_segment, f"Step {total} of {total}: Review and submit"),
    ):
        expect(segment).to_have_attribute("aria-disabled", "true")
        # The tooltip shown on focus stays out of the name, so the locked
        # text is announced once, as the description.
        segment.focus()
        expect_step(segment, name, LOCKED)
    # The tooltip text shows on keyboard focus, not only on hover.
    second.focus()
    assert second.evaluate("e => getComputedStyle(e, '::after').display") == "block"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # Every segment's tooltip stays inside a phone-width viewport.
    for index in range(total):
        segments.nth(index).focus()
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        ), index
    # Neither a click nor the keyboard moves ahead. Playwright treats an
    # aria-disabled button as disabled, so the clicks are forced.
    second.click(force=True)
    second.focus()
    page.keyboard.press("Enter")
    page.keyboard.press(" ")
    review_segment.click(force=True)
    assert step_text(page) == f"Step 1 of {total}: Welcome"
    # A tap shows no tooltip on a phone, so activating a locked segment says
    # why beside the navigation buttons; the next page change clears it.
    note = page.locator("[data-nav-error]")
    expect(note).to_be_visible()
    expect(note).to_have_text(LOCKED)
    # Next moves forward one page and opens that page's segment only.
    next_page(page)
    assert step_text(page) == f"Step 2 of {total}: Family information"
    expect(note).to_be_hidden()
    expect(second).to_have_attribute("aria-current", "step")
    assert not locked(second)
    expect_step(second, f"Step 2 of {total}: Family information. Current step")
    expect_step(first, f"Step 1 of {total}: Welcome. Completed")
    expect(first).to_have_class("family-track-done family-tip-start")
    expect(third).to_have_attribute("aria-disabled", "true")
    # Going back keeps the furthest page reached available, to return to.
    first.click()
    assert step_text(page) == f"Step 1 of {total}: Welcome"
    assert not locked(second)
    expect(third).to_have_attribute("aria-disabled", "true")
    second.click()
    assert step_text(page) == f"Step 2 of {total}: Family information"
    # Once every page has been seen, every segment moves freely. Next checks
    # each page it leaves, so the required pledge is answered on the way and
    # cleared again afterwards for Review to catch.
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    visit_every_page(page)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("")
    for index in range(total):
        assert not locked(segments.nth(index)), index
    first.click()
    page.locator("[data-step-link]").last.click()
    assert step_text(page) == f"Step {total - 1} of {total}: {titles[-1]}"
    first.click()
    # A missing required answer (the annual pledge) takes the Family to it;
    # its own error line explains it, so the note naming the question and
    # page is for screen readers only (#295).
    review_segment.click()
    assert step_text(page).endswith(": Financial stewardship")
    expect(page.get_by_label("Annual pledge in dollars")).to_be_focused()
    error = page.locator("#financial-annual-hint")
    expect(error).to_have_text("Enter an annual pledge.")
    assert unseen(note)
    expect(
        page.get_by_label("Annual pledge in dollars")
    ).to_have_accessible_description(
        re.compile("“Annual pledge” on the “Financial stewardship” page")
    )
    expect(review_segment).not_to_have_attribute("aria-current", "step")


def test_each_step_is_named_with_its_place_and_state(page, component_origin):
    """Current, completed, open but not done, and locked: each in words, never
    by color alone (#3780, UI-R-022). Review is never "Completed" before
    Submit."""
    begin(page, component_origin, paged_form(), None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    titles = step_titles(page)
    total = len(titles) + 1
    names = [f"Step {number} of {total}: {t}" for number, t in enumerate(titles, 1)]
    review_name = f"Step {total} of {total}: Review and submit"
    links = page.locator("[data-step-link]")
    review_segment = page.locator("[data-step-review]")
    financial = titles.index("Financial stewardship")
    expect_step(links.first, f"{names[0]}. Completed")
    expect_step(links.nth(financial), f"{names[financial]}. Current step")
    expect_step(links.last, names[-1], LOCKED)
    expect_step(review_segment, review_name, LOCKED)
    # Every page seen: Review can open, and is not done yet.
    visit_every_page(page)
    expect_step(links.last, f"{names[-1]}. Current step")
    expect_step(review_segment, f"{review_name}. Not done yet")
    # On Review the pages are completed; back in the form, Review still waits.
    review(page)
    jumps = page.locator("[data-step-jump]")
    expect(jumps).to_have_count(len(titles))
    for index, name in enumerate(names):
        expect_step(jumps.nth(index), f"{name}. Completed")
    expect_step(review_segment, f"{review_name}. Current step")
    jumps.first.click()
    expect_step(links.first, f"{names[0]}. Current step")
    expect_step(review_segment, f"{review_name}. Not done yet")


def test_a_page_passed_over_is_not_done_yet(page, component_origin):
    """Browser history can open a page past others: those can be opened, but
    their names say that they are not done (#3780)."""
    begin(page, component_origin, paged_form(), None)
    links = page.locator("[data-step-link]")
    expect(links.first).to_be_attached()
    total = links.count() + 1
    page.evaluate(
        """() => {
          history.pushState({familyPage: "financial"}, "");
          history.pushState({familyPage: "intro"}, "");
          history.back();
        }"""
    )
    expect(page.locator('[data-page="financial"]')).to_be_visible()
    second = page.locator('[data-step-link="household"]')
    assert not locked(second)
    expect_step(second, f"Step 2 of {total}: Family information. Not done yet")
    expect_step(links.first, f"Step 1 of {total}: Welcome. Completed")


@pytest.mark.parametrize("returning", [False, True])
def test_review_needs_every_page_even_from_browser_history(
    page, component_origin, returning
):
    """No Family, first-time or returning, reaches Review with a page unseen (#330)."""
    form = paged_form()
    if returning:
        form["last_submitted_at"] = "2026-09-28T11:15:00+00:00"
        form["last_submitted_display"] = "September 28, 2026 at 7:15 AM EDT"
    begin(page, component_origin, form, None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    review_segment = page.locator("[data-step-review]")
    expect(review_segment).to_have_attribute("aria-disabled", "true")
    review_segment.click(force=True)
    assert step_text(page).endswith(": Financial stewardship")
    # A Review entry in browser history is checked the same way: the Family
    # is taken to the first page not yet seen, with a note saying why.
    page.evaluate(
        """() => {
          history.pushState({familyPage: "review"}, "");
          history.pushState({familyPage: "financial"}, "");
          history.back();
        }"""
    )
    note = page.locator("[data-nav-error]")
    expect(note).to_contain_text("Please go through each page")
    assert step_text(page).endswith(": Additional information")
    # The note also describes the focused heading, as the alert may be missed.
    heading = page.locator("h1:focus")
    expect(heading).to_have_attribute(
        "aria-describedby", re.compile("family-nav-error")
    )
    expect(page.locator(".family-step")).not_to_contain_text("Review and submit")
    # With every page seen, Review opens.
    review_segment.click()
    expect(page.locator(".family-step")).to_contain_text("Review and submit")


def test_welcome_page_has_no_duplicate_heading_or_session_deadline(
    page, component_origin
):
    """Welcome text that brings its own heading shows it in place of the
    page's, then the answer's panel (#3091); the session deadline is not
    shown."""
    form = paged_form()
    form["content"]["welcome"] = "<h2>Welcome to the renewal</h2><p>Hello.</p>"
    begin(page, component_origin, form, None)
    welcome = page.get_by_role("heading", name="Welcome", exact=True, level=1)
    expect(welcome).to_have_class(re.compile(r"\bvisually-hidden\b"))
    expect(welcome).to_be_focused()
    headings = page.locator('[data-page="intro"]').get_by_role("heading")
    expect(headings).to_have_text(
        ["Welcome", "Welcome to the renewal", "Attending Mass and prayer services"]
    )
    expect(page.get_by_text("Session deadline")).to_have_count(0)
    expect(page.locator(".family-submitted")).to_have_count(0)


def test_returning_family_sees_when_they_last_submitted(page, component_origin):
    """The welcome page tells a returning Family their last submission time,
    in the browser's own time zone (#2681; the test browser is in Los
    Angeles), not the campaign's (the server's words, EDT here)."""
    form = paged_form()
    form["last_submitted_at"] = "2026-09-28T11:15:00+00:00"
    form["last_submitted_display"] = "September 28, 2026 at 7:15 AM EDT"
    begin(page, component_origin, form, None)
    banner = page.locator(".family-submitted")
    expect(banner).to_have_text(
        "You last submitted your renewal on September 28, 2026 at 4:15 AM PDT. "
        "You can review, change and submit again as many times as you like; "
        "your most recent submission is the one we use."
    )
    # It is information only: navigation continues normally.
    next_page(page)
    assert "Family information" in step_text(page)


def test_review_page_step_bar_jumps_back_into_editing(page, component_origin):
    """From Review, a page segment reopens that page with the answers intact."""
    begin(page, component_origin, paged_form(), None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    review(page)
    review_segment = page.locator("[data-step-review]")
    expect(review_segment).to_have_attribute("aria-current", "step")
    expect(page.locator("[data-step-link]")).to_have_count(0)
    page.locator('[data-step-jump="financial"]').click()
    assert step_text(page).endswith(": Financial stewardship")
    expect(page.get_by_label("Annual pledge in dollars")).to_have_value("0")


def viewport_top(page):
    """How far the window is scrolled down, in CSS pixels."""
    return page.evaluate("window.scrollY")


@pytest.mark.parametrize("width", [390, 1280])
def test_sign_in_and_next_show_the_top_of_the_page(page, component_origin, width):
    """Page changes scroll to the top, then focus the heading without scrolling.

    Focusing a heading alone scrolls it to the top of the viewport and hides
    the campaign title, Family name and step bar above it (#220).
    """
    page.set_viewport_size({"width": width, "height": 500})
    begin(page, component_origin, paged_form(), None)
    assert viewport_top(page) == 0
    expect(page.get_by_role("heading", level=1)).to_be_in_viewport()
    assert "#" not in page.url
    for _ in range(3):
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        next_page(page)
        assert viewport_top(page) == 0
        focused = page.evaluate("document.activeElement.tagName")
        assert focused == "H1"
        expect(page.get_by_role("heading", level=1)).to_be_in_viewport()
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    page.go_back()
    expect(page.locator("[data-page]:not([hidden]) h1")).to_be_focused()
    assert viewport_top(page) == 0


@pytest.mark.parametrize("width", [390, 1280])
def test_share_option_checkboxes_line_up_with_their_labels(
    page, component_origin, width
):
    """Each share checkbox sits beside the first line of its (wrapping) label."""
    page.set_viewport_size({"width": width, "height": 900})
    form = paged_form()
    long = (
        "We will have my bank send a check to the parish every month using "
        "our bank's online bill payment service"
    )
    form["financial"]["options"][0]["labels"] = {
        "none": long,
        "one": long,
        "many": long,
    }
    begin(page, component_origin, form, None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("100")
    boxes = page.locator('input[id^="financial-option-"]')
    expect(boxes.first).to_be_visible()
    offsets = boxes.evaluate_all(
        """inputs => inputs.map(input => {
            const label = input.closest('label');
            const text = [...label.childNodes]
                .find(n => n.nodeType === 3 && n.textContent.trim());
            const range = document.createRange();
            range.selectNodeContents(text);
            const line = range.getClientRects()[0];
            const box = input.getBoundingClientRect();
            return {
                gap: Math.abs(
                    (box.top + box.height / 2) - (line.top + line.height / 2)
                ),
                indent: [...range.getClientRects()].every(r => r.left >= box.right),
            };
        })"""
    )
    for offset in offsets:
        assert offset["gap"] <= 4, offsets
        assert offset["indent"], offsets


@pytest.mark.parametrize("width", [390, 1280])
def test_optional_closing_page_sits_between_financial_and_additional(
    page, component_origin, axe_source, width
):
    """Closing content adds one content-only step; without it there is none."""
    page.set_viewport_size({"width": width, "height": 900})
    form = paged_form()
    form["content"]["closing"] = (
        "<h2>Protect the earth</h2><p>Walk, carpool, or take public transit.</p>"
    )
    begin(page, component_origin, form, None)
    expect(page.locator('[data-step-link="intro"]')).to_be_attached()
    titles = step_titles(page)
    assert titles[-3:] == ["Financial stewardship", "Closing", "Additional information"]
    # Next checks each page it leaves; the annual pledge is required.
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    show(page, page.locator('[data-page="closing"]'))
    # The parish text's own heading is the visible title; "Closing" stays for
    # screen readers and focus only.
    expect(page.get_by_role("heading", name="Protect the earth")).to_be_visible()
    expect(page.locator("#page-closing-title")).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    next_page(page)
    expect(
        page.get_by_role("heading", name="Additional information", level=1)
    ).to_be_visible()


def test_no_closing_content_means_no_closing_step(page, component_origin):
    """Removing the closing content removes its step from the Family form."""
    begin(page, component_origin, paged_form(), None)
    expect(page.locator('[data-step-link="intro"]')).to_be_attached()
    expect(page.locator('[data-step-link="closing"]')).to_have_count(0)


def png(width, height):
    """PNG bytes for a routed campaign image."""
    stream = io.BytesIO()
    Image.new("RGB", (width, height), "green").save(stream, format="PNG")
    return stream.getvalue()


@pytest.mark.parametrize("width", [390, 1280])
def test_campaign_banner_and_page_icons(page, component_origin, axe_source, width):
    """Optional campaign images (#248) show without overflow and stay decorative."""
    page.set_viewport_size({"width": width, "height": 900})
    page.route(
        "**/branding/*.png",
        lambda route: route.fulfill(
            body=png(1024, 217) if "banner" in route.request.url else png(256, 256),
            content_type="image/png",
        ),
    )
    form = paged_form()
    form["images"] = {
        "banner": {"url": "/branding/banner.png", "width": 1024, "height": 217},
        "welcome": {"url": "/branding/welcome.png", "width": 256, "height": 256},
        "financial": {"url": "/branding/financial.png", "width": 256, "height": 256},
    }
    form["content"]["welcome"] = "<p>Welcome to the renewal.</p>"
    begin(page, component_origin, form, None)
    intro = page.locator('[data-page="intro"]')
    # The wide banner is for emails only; Welcome shows just its icon, first
    # (no returning-Family notice here), above the Welcome heading as on
    # the other pages, and so above the intro text and the answer (#3091).
    expect(page.locator("img.family-banner")).to_have_count(0)
    icon = intro.locator("img.family-page-icon")
    expect(icon).to_be_visible()
    assert icon.get_attribute("alt") == ""
    for later in ("h1", ".content-block", ".welcome-panel"):
        assert icon.evaluate(
            "(i, later) => Boolean(i.compareDocumentPosition(i.parentElement"
            ".querySelector(later)) & Node.DOCUMENT_POSITION_FOLLOWING)",
            later,
        ), later
    assert icon.evaluate("e => e.getBoundingClientRect().width") <= 100
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    # Pages without an image slot set show none.
    next_page(page)
    expect(page.locator('[data-page="household"] img')).to_have_count(0)
    show(page, page.locator('[data-page="financial"]'))
    expect(page.locator('[data-page="financial"] img.family-page-icon')).to_be_visible()


def test_no_campaign_images_means_no_images(page, component_origin):
    """A form without images renders no image elements on its pages."""
    begin(page, component_origin, paged_form(), None)
    expect(page.locator('[data-step-link="intro"]')).to_be_attached()
    expect(page.locator(".family-page img")).to_have_count(0)


@pytest.mark.parametrize("width", [390, 1280])
def test_blocked_next_says_which_question_needs_an_answer(
    page, component_origin, width
):
    """Next on the financial page without a share method explains itself once."""
    page.set_viewport_size({"width": width, "height": 900})
    form = paged_form()
    form["additional_enabled"] = True
    begin(page, component_origin, form, None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("1200")
    page.get_by_label("Pledge frequency (required)").select_option("monthly")
    before = step_text(page)
    next_page(page)
    assert step_text(page) == before
    # The group's own error line explains it; no second note (#295).
    note = page.locator("[data-nav-error]")
    expect(page.locator("#financial-shares-error")).to_be_visible()
    expect(note).to_be_hidden()
    focused = page.locator(":focus")
    expect(focused).to_have_attribute("aria-describedby", "financial-shares-error")
    # Focus brings the group into view above the sticky navigation.
    box, nav = focused.bounding_box(), page.locator(".family-nav").bounding_box()
    assert box and nav and box["y"] >= 0 and box["y"] + box["height"] <= nav["y"]
    # Only the share group is outlined in red, not the whole pledge section.
    for selector in (".financial-pledge", "#financial-section"):
        width = page.locator(selector).evaluate(
            "e => getComputedStyle(e).borderTopWidth"
        )
        assert width in ("0px", "1px"), (selector, width)
    group = page.locator("fieldset.choice-group")
    # The outline's second pixel is drawn inside, so it moves nothing (#2598).
    expect(group).to_have_css("border-top-color", "rgb(180, 32, 32)")
    expect(group).to_have_css("border-top-width", "1px")
    expect(group).to_have_css("box-shadow", "rgb(180, 32, 32) 0px 0px 0px 1px inset")
    # Fixing the answer moves on.
    page.locator('#financial-section input[id^="financial-option-"]').first.check()
    next_page(page)
    expect(note).to_be_hidden()
    assert step_text(page) != before
    assert page.locator('[aria-describedby~="family-nav-error"]').count() == 0


def test_member_section_is_not_outlined_by_an_invalid_field(page, component_origin):
    """A Member's own invalid field doesn't draw a red box around the section."""
    begin(page, component_origin, paged_form(), None)
    first = show(page, page.get_by_label("First name (required)").first)
    first.fill("")
    next_page(page)
    expect(page.locator("[data-nav-error]")).to_be_hidden()
    section = page.locator("fieldset.member-section:visible").first
    assert section.evaluate("e => getComputedStyle(e).borderTopWidth") == "0px"


def test_blocked_review_opens_a_question_on_another_page(page, component_origin):
    """An added Member's missing name stops Review and opens that page."""
    begin(page, component_origin, paged_form(), None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    add = show(
        page,
        page.get_by_role("button", name="Add a household member", include_hidden=True),
    )
    add.click()
    name = page.locator("#" + page.locator(":focus").get_attribute("id"))
    key = name.evaluate("e => e.closest('[data-page]').dataset.page")
    # Next checks the page being left, so the new person needs a name to be
    # passed; clear it again once every page has been seen.
    name.fill("Jamie")
    visit_every_page(page)
    page.locator(f'[data-step-link="{key}"]').click()
    name.fill("")
    page.locator('[data-step-link="intro"]').click()
    page.locator("[data-step-review]").click()
    expect(page.locator(f'[data-page="{key}"]')).to_be_visible()
    # The focused name shows its own error line, so sighted Families see no
    # second note; a screen reader still hears which page Review opened.
    focused = page.locator(":focus")
    expect(focused).to_have_id(re.compile(r"-first_name$"))
    expect(page.locator(f"#{focused.get_attribute('id')}-inline-error")).to_be_visible()
    assert unseen(page.locator("[data-nav-error]"))
    title = page.locator(f'[data-page="{key}"] h1').inner_text()
    expect(focused).to_have_accessible_description(
        re.compile(f"“First name” on the “{re.escape(title)}” page")
    )


FIRST_CONTROL = """page => {
  const control = [...page.querySelectorAll('input, select, textarea, button, summary')]
    .find(e => e.getClientRects().length && !e.closest('.visually-hidden'));
  const nav = document.querySelector('.family-nav').getBoundingClientRect();
  return {top: control.getBoundingClientRect().top, visible: nav.top, id: control.id};
}"""


def first_member_page(page, component_origin, form):
    """Open the first Member's page at 390x844 with the default Member and
    Ministry texts, and return its key."""
    from parishkit.stewardship.accounts.content_defaults import PAGES

    page.set_viewport_size({"width": 390, "height": 844})
    form["content"]["member_census"] = PAGES["member_census"]
    form["content"]["ministry"] = PAGES["ministry"]
    begin(page, component_origin, form, None)
    key = page.locator("[data-step-link^=member-]").first.get_attribute(
        "data-step-link"
    )
    show(page, page.locator(f'[data-page="{key}"]'))
    return key


def test_ministry_page_first_control_fits_a_phone(page, component_origin):
    """#292: at 390x844 a Ministry-only Member page's first control shows
    without scrolling."""
    key = first_member_page(page, component_origin, ministry_form(census=False))
    found = page.locator(f'[data-page="{key}"]').evaluate(FIRST_CONTROL)
    # Visible without scrolling: above the sticky navigation, and so also
    # within the 844 px viewport.
    assert found["top"] < found["visible"] <= 844, found


# The All correct answer's whole box, and the sticky navigation's top.
ALL_CORRECT = """page => {
  const box = page.querySelector('[id$="-card-ok"]').closest('label')
    .getBoundingClientRect();
  const nav = document.querySelector('.family-nav').getBoundingClientRect();
  return {bottom: box.bottom, visible: nav.top};
}"""

# Fields outside the card's usual facts, each listed with its mark (#2668).
MARKS = [
    ("nickname", {"value": "Al", "changed": True}),
    ("work_phone", {"value": "(202) 555-0199", "conflict": True}),
]


@pytest.mark.parametrize("marked", [0, 1, 2])
def test_member_card_answers_fit_a_phone(page, component_origin, marked):
    """#292: at 390x844 the summary card's All correct answer shows whole
    without scrolling, with 0, 1 or 2 marked facts in the card.

    The parish's Ministry text sits just above the Ministry participation
    card it describes (#2998), not above the census card (option (a),
    Administrator, 2026-12-05, on #2680), and shows once in the form.
    """
    form = paged_form()
    for name, values in MARKS[:marked]:
        member_field(form, name).update(values)
    key = first_member_page(page, component_origin, form)
    member = page.locator(f'[data-page="{key}"]')
    # The census card's facts (the Ministry card below has its own).
    census = member.locator(f"#{key}-card .member-facts dt")
    expect(census).to_have_count(6 + marked)
    found = member.evaluate(ALL_CORRECT)
    # The answer's bottom edge is above the sticky navigation, and so also
    # within the 844 px viewport.
    assert found["bottom"] <= found["visible"] <= 844, found
    intro = page.locator(
        ".content-block",
        has_text="Every talent is a gift from God. Check each person’s ministries",
    )
    expect(intro).to_have_count(1)
    assert intro.evaluate(
        "e => e.closest('[data-page]') === document.querySelector("
        f"'[data-page=\"{key}\"]') && "
        "e.nextElementSibling.matches('[id$=-ministry-card]')"
    )


def test_ministry_choice_labels_wrap_on_a_phone(page, component_origin):
    """The longer choice labels stay inside their row at 320 and 390 px."""
    page.set_viewport_size({"width": 320, "height": 844})
    begin(page, component_origin, ministry_form(census=False), None)
    choir = page.get_by_role("group", name="Choir", include_hidden=True)
    stop = show(page, choir.get_by_label("Stop"))
    expect(stop).to_be_visible()
    row = choir.bounding_box()
    for label in choir.locator("label").all():
        box = label.bounding_box()
        assert (
            box["x"] >= row["x"] and box["x"] + box["width"] <= row["x"] + row["width"]
        )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_review_lists_continuing_ministries_one_per_line(page, component_origin):
    """Continuing ministries are among a person's unchanged details (#3088)."""
    form = ministry_form(census=False)
    form["ministries"]["options"].append({"id": 11, "name": "Greeters"})
    form["ministries"]["members"]["3"]["current"] = [4, 11]
    begin(page, component_origin, form, None)
    review(page)
    page.locator(".review-details > summary").click()
    details = page.locator(".review-details")
    expect(details.locator("dt")).to_have_text(["Continuing ministry"])
    expect(details.locator("dd")).to_have_text(["Choir", "Greeters"])
    expect(details.locator("dd").first).to_be_visible()


WELCOME_ORDER = """() => {
  const tag = e => e.matches('.notice[role=status]')
      && e.textContent.startsWith('Testing mode') ? 'banner'
    : e.matches('.family-submitted') ? 'notice'
    : e.matches('#family-flow > .fam-context') ? 'family'
    : e.matches('[data-page=intro] img.family-page-icon') ? 'icon'
    : e.matches('[data-page=intro] h1:not(.visually-hidden)') ? 'welcome'
    : e.matches('[data-page=intro] .welcome-panel') ? 'answer'
    : e.matches('[data-page=intro] .content-block') ? 'text' : null;
  return [...document.querySelectorAll('main *')].filter(e => e.getClientRects().length)
    .map(tag).filter(Boolean);
}"""


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("", ["welcome"]),
        ("<p>Welcome, all.</p>", ["welcome", "text"]),
        ("<h2>Hello</h2><p>Welcome, all.</p>", ["text"]),
    ],
    ids=["no-text", "text", "text-with-heading"],
)
@pytest.mark.parametrize("testing", [True, False])
@pytest.mark.parametrize("submitted", [True, False])
def test_welcome_order_banner_notice_family_icon(
    page, component_origin, testing, submitted, text, shown
):
    """#292: Testing banner, last-submitted notice, Family heading, then
    icon; then the Welcome heading (unless the parish's text brings its
    own), that text and the answer (#3091)."""
    from .test_family_response import prepare

    page.route(
        "**/branding/*.png",
        lambda route: route.fulfill(body=png(256, 256), content_type="image/png"),
    )
    form = paged_form()
    form["testing"] = testing
    form["content"]["welcome"] = text
    form["images"] = {
        "welcome": {"url": "/branding/welcome.png", "width": 256, "height": 256},
    }
    if submitted:
        form["last_submitted_at"] = "2026-09-28T11:15:00+00:00"
        form["last_submitted_display"] = "September 28, 2026 at 7:15 AM EDT"
    prepare(page, component_origin, testing=testing, form=form)
    expect(page.locator('[data-page="intro"]')).to_be_visible()
    expected = (
        (["banner"] if testing else [])
        + (["notice"] if submitted else [])
        + ["family", "icon", *shown, "answer"]
    )
    assert page.evaluate(WELCOME_ORDER) == expected
    # The focused Welcome heading is described by the notice, so screen
    # readers hear it even though it sits above the focus.
    welcome_heading = page.locator('[data-page="intro"] h1')
    if submitted:
        # In Testing the banner's words come first, on this first load only
        # (#3115, test_family_notices.py).
        expect(welcome_heading).to_have_attribute(
            "aria-describedby",
            ("family-testing-text " if testing else "") + "family-last-submitted",
        )
        expect(welcome_heading).to_be_focused()
        expect(welcome_heading).to_have_accessible_description(
            re.compile("You last submitted your renewal")
        )
    else:
        assert welcome_heading.get_attribute("aria-describedby") == (
            "family-testing-text" if testing else None
        )
    # The notice belongs to the Welcome page only.
    next_page(page)
    expect(page.locator(".family-submitted")).to_be_hidden()
    page.locator('[data-step-link="intro"]').click()
    if submitted:
        expect(page.locator(".family-submitted")).to_be_visible()


def test_parish_text_page_links_open_in_a_new_tab(page, component_origin):
    """Following a link in parish text never discards the tab's answers (#300)."""
    form = paged_form()
    form["content"]["welcome"] = (
        '<p><a href="https://example.org/give">Give online</a>, '
        '<a href="/files/guide">the guide</a>, '
        '<a href="mailto:office@example.org">office@example.org</a>, '
        '<a href="MAILTO:desk@example.org">desk@example.org</a>, '
        '<a href="Tel:+15555550100">call</a> or '
        '<a href="/family/">return to your form</a>.</p>'
    )
    begin(page, component_origin, form, None)
    block = page.locator('[data-page="intro"] .content-block')
    for name in ("Give online", "the guide"):
        link = block.get_by_role("link", name=name)
        expect(link).to_have_attribute("target", "_blank")
        assert set(link.get_attribute("rel").split()) >= {"noopener", "noreferrer"}
    # Email and phone links (any case) and a link back to this form stay.
    for name in (
        "office@example.org",
        "desk@example.org",
        "call",
        "return to your form",
    ):
        assert block.get_by_role("link", name=name).get_attribute("target") is None


# Each visible button of the sticky bar, in DOM order, with its slot, its
# shown text and accessible label, and its box relative to the bar (#1933).
BUTTON_ROW = """() => {
  const nav = [...document.querySelectorAll('.family-nav')]
    .find(n => n.checkVisibility());
  // The bar spans the window; its slots are placed in its content box, the
  // form's column (#2648).
  const style = getComputedStyle(nav), outer = nav.getBoundingClientRect();
  const bar = {left: outer.left + parseFloat(style.paddingLeft),
    right: outer.right - parseFloat(style.paddingRight),
    top: outer.top + parseFloat(style.paddingTop), width: 0};
  bar.width = bar.right - bar.left;
  return {width: Math.round(bar.width), buttons: [...nav.querySelectorAll('button')]
    .filter(b => b.checkVisibility()).map(b => {
      const box = b.getBoundingClientRect();
      return {slot: b.dataset.navSlot, shown: b.innerText.trim(),
        name: b.getAttribute('aria-label') || b.textContent,
        left: Math.round(box.left - bar.left), right: Math.round(bar.right - box.right),
        center: Math.round((box.left + box.right) / 2 - (bar.left + bar.right) / 2),
        top: Math.round(box.top - bar.top), width: Math.round(box.width),
        height: Math.round(box.height)};
    })};
}"""

LONG_PARISH = "Saint Elizabeth Ann Seton Parish"


@pytest.mark.parametrize(
    ("width", "scheme", "parish"),
    [
        (1280, "light", None),
        (700, "light", LONG_PARISH),
        (641, "light", LONG_PARISH),
        (390, "light", None),
        (360, "light", None),
        (320, "light", None),
        (320, "light", LONG_PARISH),
        (390, "dark", None),
    ],
)
def test_button_row_keeps_back_left_action_centered_next_right(
    page, component_origin, width, scheme, parish
):
    """#1933: one three-slot row on every step, so no button ever moves.

    Back is at the bar's left edge, the action (Cancel and sign out) centered
    and Next at the right edge, on every step including the first, where Back
    is absent, all on one line at every width. On Review, Submit takes Next's
    slot at the right edge (#3087) and the middle is empty. A phone shows
    short labels ("Back · Sign out · Next", "Back · Submit") with 44 px tap
    targets, while each button keeps its full label as its accessible name.
    """
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=scheme)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    form = paged_form()
    if parish:
        form["parish_name"] = parish
    submit = "Submit to " + form["parish_name"]
    begin(page, component_origin, form, None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    page.locator('[data-step-link="intro"]').click()
    narrow = width <= 640
    seen = {}
    count = page.locator("[data-step-link]").count()
    for index in range(count + 1):
        if index == count:
            next_page(page)
            expect(page.get_by_role("button", name="Back to edit")).to_be_visible()
        row = page.evaluate(BUTTON_ROW)
        slots = [button["slot"] for button in row["buttons"]]
        # DOM (and so Tab) order is the visual order: Back, action, Next.
        expected = ["back", "action", "next"]
        if index == 0:
            expected = ["action", "next"]
        elif index == count:
            expected = ["back", "next"]
        assert slots == expected, (index, row)
        # Full accessible names everywhere; a phone shows only the first word,
        # except Cancel and sign out, which reads "Sign out", as its dialog
        # says (#3089).
        names = {"back": "Back", "action": "Cancel and sign out", "next": "Next"}
        if index == count:
            names = {"back": "Back to edit", "next": submit}
        for button in row["buttons"]:
            slot = button["slot"]
            assert button["name"] == names[slot], (index, button)
            shown = names[slot].split()[0] if narrow else names[slot]
            if narrow and names[slot] == "Cancel and sign out":
                shown = "Sign out"
            assert button["shown"] == shown, (index, button)
            if narrow:
                assert button["height"] >= 44 and button["width"] >= 44, button
            if slot == "back":
                assert button["left"] == 0, (index, button)
            elif slot == "next":
                assert button["right"] == 0, (index, button)
            else:
                assert abs(button["center"]) <= 1, (index, button)
            # Nothing moves between steps: each slot keeps its place, by the
            # edge it is held to (Review's Submit is wider than Next).
            across = {"back": "left", "action": "center", "next": "right"}[slot]
            across = button[across]
            place = (across, button["top"])
            assert seen.setdefault(slot, place) == place, (index, slot, place)
        # One line on every step at every width.
        tops = {button["top"] for button in row["buttons"]}
        assert len(tops) == 1, (index, row)
        if index < count - 1:
            next_page(page)
        elif index == count - 1:
            # The last page's Next is the form's submit, in the same slot.
            expect(page.locator("[data-page-review]")).to_be_visible()
    # The editing pages carry Cancel in the bar; Review shows the page's own
    # Cancel below the flow again, so there is always exactly one.
    expect(page.get_by_role("button", name="Cancel and sign out")).to_have_count(1)
    expect(page.get_by_role("button", name=submit)).to_be_visible()
    page.get_by_role("button", name="Back to edit").click()
    cancel = page.get_by_role("button", name="Cancel and sign out")
    expect(cancel).to_have_count(1)
    expect(cancel).to_have_attribute("form", "family-cancel")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not errors


# Review's own Cancel and sign out (#3087): its form, its look, and where it
# sits against the last Review panel and the bar, with the page scrolled to
# its end.
REVIEW_CANCEL = """() => {
  const form = document.getElementById('family-cancel');
  const button = form.querySelector('button');
  const style = getComputedStyle(button), box = button.getBoundingClientRect();
  const panels = [...document.querySelectorAll('#family-flow .review-panel')];
  const last = panels.at(-1);
  const bar = [...document.querySelectorAll('.family-nav')]
    .find(n => n.checkVisibility()).getBoundingClientRect();
  return {method: form.method, action: new URL(form.action).pathname,
    token: Boolean(form.querySelector('[name=csrfmiddlewaretoken]')?.value),
    type: button.type, border: style.borderTopColor,
    background: style.backgroundColor,
    afterPanels: panels.length > 0 && panels.every(panel =>
      panel.compareDocumentPosition(form) & Node.DOCUMENT_POSITION_FOLLOWING),
    belowLast: box.top >= last.getBoundingClientRect().bottom,
    aboveBar: box.bottom <= bar.top,
    size: [Math.round(box.width), Math.round(box.height)]};
}"""
TRANSPARENT = "rgba(0, 0, 0, 0)"


@pytest.mark.parametrize(("width", "height"), [(320, 640), (390, 844), (1366, 768)])
def test_review_keeps_submit_right_and_cancel_quiet_at_the_end(
    page, component_origin, axe_source, width, height
):
    """#3087: Review's Submit sits where Next does, apart from Back.

    Submit takes Next's slot at the bar's right edge, on Next's line, as the
    primary button does on every page (UI-R-040, Nielsen 4), and Back to edit
    is well clear of it (UI-A-004: at least the row's two gaps, never the
    touching buttons a centred Submit gave at 320 px). Cancel and sign out
    is a quiet link at the end of the Review content, after every panel and
    clear of the bar, and in focus order before the bar's Back and Submit,
    as drawn (Stepper button row: the document order is the visual order;
    WCAG 2.4.3). It is still its form's submit button: pressing it posts the
    sign-out with the CSRF token, as before. The page is axe-clean.
    """
    page.set_viewport_size({"width": width, "height": height})
    page.emulate_media(color_scheme="light")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, paged_form(), None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    editing = {b["slot"]: b for b in page.evaluate(BUTTON_ROW)["buttons"]}
    assert review(page)
    submit = page.get_by_role("button", name="Submit to Sample Parish")
    expect(submit).to_be_visible()
    row = page.evaluate(BUTTON_ROW)
    found = {b["slot"]: b for b in row["buttons"]}
    assert list(found) == ["back", "next"], row
    back, submitted = found["back"], found["next"]
    assert submitted["name"] == "Submit to Sample Parish", row
    assert back["left"] == 0 and back["top"] == editing["back"]["top"], row
    assert submitted["right"] == editing["next"]["right"] == 0, (editing, row)
    assert submitted["top"] == editing["next"]["top"], (editing, row)
    gap = row["width"] - back["width"] - submitted["width"]
    assert gap >= 16, row
    # The page's own Cancel, quiet, last in the content above the bar.
    cancels = page.get_by_role("button", name="Cancel and sign out")
    expect(cancels).to_have_count(1)
    cancel = page.locator("#family-cancel").get_by_role(
        "button", name="Cancel and sign out"
    )
    expect(cancel).to_be_visible()
    page.evaluate("window.scrollTo(0, 1e6)")
    place = page.evaluate(REVIEW_CANCEL)
    assert place["method"] == "post" and place["action"] == "/family/logout"
    assert place["token"] and place["type"] == "submit", place
    assert place["border"] == TRANSPARENT and place["background"] == TRANSPARENT
    assert place["afterPanels"] and place["belowLast"] and place["aboveBar"], place
    assert min(place["size"]) >= 24, place
    # Focus goes from the content's end to the bar: Cancel, Back, Submit.
    cancel.focus()
    tab_to_next(page)
    expect(page.get_by_role("button", name="Back to edit")).to_be_focused()
    tab_to_next(page)
    expect(submit).to_be_focused()
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # It still signs out: a POST of the form, with its token.
    sign_outs = []

    def sign_out(route):
        """Record the sign-out sent, and answer it."""
        sign_outs.append((route.request.method, route.request.post_data or ""))
        route.fulfill(body="Signed out")

    page.route("**/family/logout", sign_out)
    cancel.click()
    answer(page)
    expect(page.locator("body")).to_have_text("Signed out")
    assert len(sign_outs) == 1
    assert sign_outs[0][0] == "POST" and "csrfmiddlewaretoken=" in sign_outs[0][1]
    assert not errors


# The visible bar's box, the window's height, the page's scroll range and the
# bottom of the content above the bar (the flow's last visible box), and
# whether the bar's buttons keep to the flow's column (#2063, #2648).
BAR_PLACE = """() => {
  const bar = [...document.querySelectorAll('.family-nav')]
    .find(n => n.checkVisibility()).getBoundingClientRect();
  const flow = document.querySelector('main > .flow');
  const boxes = [...flow.querySelectorAll('*')].filter(e => e.checkVisibility()
    && !e.closest('.visually-hidden')).map(e => e.getBoundingClientRect());
  // The bar spans the window (#2648); its buttons keep to the flow's column:
  // the two content boxes (inside their padding) line up.
  const inner = (element, box) => { const style = getComputedStyle(element);
    return [box.left + parseFloat(style.paddingLeft),
      box.right - parseFloat(style.paddingRight)]; };
  const nav = [...document.querySelectorAll('.family-nav')]
    .find(n => n.checkVisibility());
  const [barLeft, barRight] = inner(nav, bar);
  const [left, right] = inner(flow, flow.getBoundingClientRect());
  return {top: bar.top, bottom: bar.bottom, view: innerHeight,
    scroll: document.documentElement.scrollHeight - innerHeight,
    content: Math.max(...boxes.map(box => box.bottom)),
    column: Math.abs(barLeft - left) < 1 && Math.abs(barRight - right) < 1};
}"""


@pytest.mark.parametrize("width", [320, 1280])
def test_button_row_is_always_at_the_bottom_of_the_screen(
    page, component_origin, width
):
    """#2063: the bar is along the screen's bottom whatever the page's height.

    A page shorter than the screen (Welcome) puts the bar at the bottom edge,
    not right under the content, without making the page scroll. A page taller
    than the screen (Review) keeps it there at the top, midway and at the end,
    and the bar never covers the content at the end. The bar spans the flow's
    column at every width. The site footer stays hidden on both (#2354).
    """
    page.set_viewport_size({"width": width, "height": 900})
    begin(page, component_origin, paged_form(), None)
    expect(page.get_by_role("heading", name="Welcome", level=1)).to_be_focused()
    for height in (900, 2000):
        page.set_viewport_size({"width": width, "height": height})
        place = page.evaluate(BAR_PLACE)
        assert abs(place["bottom"] - place["view"]) < 1, (height, place)
        assert place["scroll"] == 0 and place["column"], (height, place)
        assert place["content"] <= place["top"], (height, place)
    # The site footer is in the layout but hidden on every form step and on
    # Review, so nothing sits below the bar (#2354).
    footer = page.locator("footer.site-footer")
    expect(footer).to_have_count(1)
    expect(footer).to_be_hidden()
    page.set_viewport_size({"width": width, "height": 800})
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    assert review(page)
    expect(page.get_by_role("button", name="Back to edit")).to_be_visible()
    # A short screen, since each person's details start closed (#3088):
    # Review is taller than it by more than half a window. The
    # middle is taken of the scroll range, not of the page, so the top, the
    # middle and the end below are three different places at every width.
    page.set_viewport_size({"width": width, "height": 480})
    assert page.evaluate(BAR_PLACE)["scroll"] > 400
    middle = "(document.documentElement.scrollHeight - innerHeight) / 2"
    for where in ("0", middle, "1e6"):
        page.evaluate(f"window.scrollTo(0, {where})")
        place = page.evaluate(BAR_PLACE)
        assert abs(place["bottom"] - place["view"]) < 1, (where, place)
        assert place["column"], (where, place)
    # At the end, the content (Review's own Cancel and sign out last) stops
    # above the bar, with the bar's 1.5rem gap (to the pixel: the stuck bar
    # snaps to whole pixels, the content does not).
    assert round(place["top"] - place["content"]) >= 24, place
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    expect(footer).to_be_hidden()
