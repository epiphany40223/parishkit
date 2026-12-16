"""The Family form's remaining pages on the family layer (#2681, F4 of #2582).

Financial stewardship is the parish's words, then one family panel for the
pledge, with the share methods a section of it rather than a box in its
box; Review's sections are family panels with their Edit button on the
heading row, the Family's envelope number and registration date among the
census facts, and a Member's facts grouped as on their own page; the
thank-you page says so in a success notice; and a returning Family sees
their last submission time in the browser's own time zone.
"""

import re

import pytest

from ..test_financial_answers import CHECK, OTHER
from .test_components import axe_violations
from .test_family_financial import financial_form
from .test_family_pages import paged_form
from .test_family_response import (
    expect,
    household,
    member_field,
    prepare,
    review,
    show,
)
from .waits import eventually, painted

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each Review panel's heading and Edit button, and whether the two share a
# row (the button's middle lies within the heading's line box).
HEADER_ROWS = """() => [...document.querySelectorAll(".review-panel")].map((panel) => {
  const heading = panel.querySelector(".review-header > h2");
  const button = panel.querySelector(".review-header > [data-review-edit]");
  const h = heading.getBoundingClientRect(), b = button.getBoundingClientRect();
  const middle = b.top + b.height / 2;
  return {heading: heading.textContent, name: button.textContent,
    row: middle > h.top && middle < h.bottom && b.left >= h.right};
})"""


# Where each shown label and legend sits on the page.
PLACES = """nodes => nodes.filter((n) => n.checkVisibility())
  .map((n) => n.getBoundingClientRect().top + scrollY)"""


def at_end(page):
    """Scroll to the page's end and let it rest, so the sticky row covers no
    control for axe (as test_family_member_pages.py explains)."""
    painted(page)
    eventually(
        page,
        """() => { const end = document.documentElement.scrollHeight;
          window.scrollTo(0, end);
          return Math.ceil(window.scrollY + window.innerHeight) >= end; }""",
    )
    painted(page)


def pledge(page, amount="1200"):
    """A pledge of ``amount``; a positive one paid monthly, by check."""
    show(page, page.get_by_label("Annual pledge in dollars")).fill(amount)
    if amount != "0":
        page.get_by_label("Pledge frequency").select_option("monthly")
        page.locator(f"#financial-option-{CHECK}").check()


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_review_sections_are_panels_with_edit_on_the_heading_row(
    page, component_origin, axe_source, width
):
    """Every section's Edit sits on its heading's row, named in full."""
    page.set_viewport_size({"width": width, "height": 844})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    form = paged_form()
    form["additional_enabled"] = True
    form["family"]["registration_date"] = "2001-05-06"
    prepare(page, component_origin, form=form)
    show(page, page.locator("#cannot-attend")).check()
    pledge(page)
    assert review(page)
    expect(page.get_by_role("heading", name="Review and submit")).to_be_focused()
    rows = page.evaluate(HEADER_ROWS)
    assert [row["heading"] for row in rows] == [
        "Welcome",
        "Family census",
        "Alex Sample",
        "Financial stewardship",
        "Additional information",
    ]
    assert all(row["row"] for row in rows), rows
    for row in rows:
        # "Edit" shows; the section's name completes it for screen readers.
        button = page.get_by_role("button", name="Edit " + row["heading"], exact=True)
        expect(button).to_be_visible()
        assert shown_text(button) == "Edit"
    # The parish record's two facts lead the census panel; no unnamed panel.
    expect(page.locator(".family-summary")).to_have_count(0)
    census = page.locator(".review-panel").nth(1)
    expect(census.locator("dt").first).to_have_text("Envelope number")
    expect(census.locator("dd").first).to_have_text("123")
    expect(census.locator("dt").nth(1)).to_have_text("Registration date")
    expect(census.locator("dd").nth(1)).to_have_text("May 6, 2001")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    at_end(page)
    assert axe_violations(page, axe_source) == []
    assert errors == []


# How many lines the date of a "label: date" paragraph takes.
DATE_LINES = """line => {
  const last = line.lastChild, range = document.createRange();
  range.selectNodeContents(last);
  if (last === line.firstChild) range.setStart(last, last.data.indexOf(": ") + 2);
  return new Set([...range.getClientRects()].map(box => Math.round(box.top))).size;
}"""


@pytest.mark.parametrize("date", [None, "2001-05-06"])
def test_the_registration_date_shows_only_when_there_is_one(
    page, component_origin, date
):
    """No line says "Not available" for a Family without one (#3260, #3306)."""
    form = paged_form()
    form["family"]["registration_date"] = date
    prepare(page, component_origin, form=form)
    show(page, page.locator("#household-section"))
    shown = ["Registration date: May 6, 2001"] if date else []
    # The envelope number keeps its panel either way.
    expect(page.locator(".family-summary p")).to_have_text(
        ["Envelope number: 123", *shown]
    )
    if date:
        # On the narrowest phone the date moves down whole, never in two parts.
        page.set_viewport_size({"width": 320, "height": 844})
        assert page.locator(".family-summary p").nth(1).evaluate(DATE_LINES) == 1
        page.set_viewport_size({"width": 1280, "height": 720})
    pledge(page)
    assert review(page)
    census = page.locator(".review-panel", has_text="Family census")
    terms = census.locator("dt").all_text_contents()
    assert terms[0] == "Envelope number"
    assert terms.count("Registration date") == len(shown)
    if date:
        assert terms[1] == "Registration date"
        expect(census.locator("dd").nth(1)).to_have_text("May 6, 2001")


def shown_text(locator):
    """A control's words as drawn, without its screen-reader-only part."""
    return locator.evaluate(
        """e => [...e.childNodes]
          .filter((n) => !n.classList?.contains("visually-hidden"))
          .map((n) => n.textContent).join("").trim()"""
    )


def test_review_groups_a_members_facts_as_their_page(page, component_origin):
    """Name, About, Contact and Ministries, in the Member page's order.

    An optional field shows only when it holds a value or the Family changed
    it (Administrator, 2026-12-05, on #2682): empty and untouched, it is left
    out; a parish value the Family cleared shows as "Not provided", Updated;
    a value the Family filled in shows, Updated.
    """
    form = paged_form()
    member_field(form, "middle_name")["value"] = "Lee"
    member_field(form, "suffix")["value"] = "Jr."
    member_field(form, "work_phone")["value"] = "(502) 555-0100"
    prepare(page, component_origin, form=form)
    show(page, page.locator("#member-3-nickname")).fill("Al")
    page.locator("#member-3-middle_name").fill("")
    # Typed and then erased again: no change, so still left out.
    page.locator("#member-3-prefix").fill("Dr.")
    page.locator("#member-3-prefix").fill("")
    pledge(page, "0")
    assert review(page)
    member = page.locator(".review-panel").filter(
        has=page.get_by_role("heading", name="Alex Sample")
    )
    expect(member.locator(":scope > h3")).to_have_text(
        ["Name", "About", "Contact", "Ministries"]
    )
    terms = member.locator("dl").evaluate_all(
        "lists => lists.map((list) => [...list.querySelectorAll('dt')]"
        ".map((term) => term.textContent))"
    )
    # Prefix, maiden name, marital status, mobile and home phone are empty
    # and untouched, so they are left out; required fields always show.
    assert terms[0] == ["First name", "Middle name", "Last name", "Suffix", "Nickname"]
    assert terms[1] == ["Birth date", "Gender", "Primary spoken language"]
    assert terms[2] == ["Email address", "Work phone"]
    # The cleared middle name: an empty value reads quieter than a real one,
    # with the words unchanged, and carries its Updated mark.
    empty = member.locator("xpath=.//dt[text()='Middle name']/following-sibling::dd[1]")
    expect(empty).to_have_text(re.compile("^Not provided"))
    expect(empty).to_have_class(re.compile(r"\breview-empty\b"))
    expect(empty.locator(".family-updated")).to_have_count(1)
    given = member.locator("dd", has_text="alex@example.org")
    expect(given).not_to_have_class(re.compile(r"\breview-empty\b"))
    assert empty.evaluate("e => getComputedStyle(e).color") != given.evaluate(
        "e => getComputedStyle(e).color"
    )
    # A changed value keeps its Updated mark.
    nickname = member.locator("xpath=.//dt[text()='Nickname']/following-sibling::dd[1]")
    expect(nickname).to_contain_text("Al")
    expect(nickname.locator(".family-updated")).to_have_count(1)


def test_review_shows_a_field_the_parish_does_not_have(page, component_origin):
    """An unavailable Member field shows on Review though optional and empty.

    The parish has no email for this Member (Administrator, 2026-12-05, on
    #2682): the fact reads "Not available in parish records", quietly, and
    the Contact heading stays; other empty, untouched optional fields stay
    out.
    """
    form = paged_form()
    email = member_field(form, "email")
    email["value"] = ""
    email["available"] = False
    prepare(page, component_origin, form=form)
    pledge(page, "0")
    assert review(page)
    member = page.locator(".review-panel").filter(
        has=page.get_by_role("heading", name="Alex Sample")
    )
    expect(member.locator(":scope > h3").filter(has_text="Contact")).to_have_count(1)
    fact = member.locator(
        "xpath=.//dt[text()='Email address']/following-sibling::dd[1]"
    )
    expect(fact).to_have_text("Not available in parish records")
    expect(fact).to_have_class(re.compile(r"\breview-empty\b"))
    # Optional, empty, untouched and available: still left out.
    expect(member.locator("dt", has_text="Home phone")).to_have_count(0)


def test_review_of_a_member_with_a_request_has_no_groups(page, component_origin):
    """A household request is shown alone, as before."""
    prepare(page, component_origin, form=paged_form())
    household(page, "moved_household")
    pledge(page, "0")
    assert review(page)
    member = page.locator(".review-panel").filter(
        has=page.get_by_role("button", name=re.compile("^Edit Alex Sample$"))
    )
    expect(member.get_by_text("Requested change: no longer a member")).to_be_visible()
    expect(member.locator("h3, dl")).to_have_count(0)


def test_review_keeps_the_familys_line_breaks(page, component_origin):
    """Additional information reads as typed, its line breaks kept."""
    prepare(page, component_origin, form=paged_form())
    pledge(page, "0")
    show(page, page.get_by_label("Additional information (optional)")).fill(
        "Line one\nLine two"
    )
    assert review(page)
    text = page.locator(".review-panel .review-text")
    assert text.inner_text() == "Line one\nLine two"


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_financial_page_is_the_parish_text_then_one_pledge_panel(
    page, component_origin, axe_source, width
):
    """The parish's words lead; the share methods are a section, not a box."""
    page.set_viewport_size({"width": width, "height": 844})
    form = financial_form()
    form["content"]["financial"] = "<p>Please consider your gift.</p>"
    prepare(page, component_origin, form=form)
    panel = show(page, page.locator("#financial-section"))
    words = page.get_by_text("Please consider your gift.")
    assert words.evaluate(
        "(e, panel) => !panel.contains(e) && Boolean(e.compareDocumentPosition(panel)"
        " & Node.DOCUMENT_POSITION_FOLLOWING)",
        panel.element_handle(),
    )
    expect(panel.locator(":scope > h2")).to_have_text("Your 2055 pledge")
    page.get_by_label("Annual pledge in dollars").fill("1200")
    page.get_by_label("Pledge frequency").select_option("monthly")
    group = page.locator("fieldset.share-group")
    sides = """e => { const s = getComputedStyle(e);
      return [s.borderTopColor, s.borderRightColor, s.borderBottomColor,
        s.borderLeftColor, s.borderTopWidth, s.borderLeftWidth]; }"""
    top, right, bottom, left, top_width, left_width = group.evaluate(sides)
    # A divider above, no box: the other sides keep their width, unseen.
    assert top != left and right == bottom == left == "rgba(0, 0, 0, 0)"
    assert top_width == left_width
    places = group.locator("label, legend").evaluate_all(PLACES)
    # Next without a share method outlines the group, and moves nothing.
    page.locator("[data-page-next]").dispatch_event("click")
    expect(page.locator(f"#financial-option-{CHECK}")).to_be_focused()
    expect(page.locator("#financial-shares-error")).to_be_visible()
    painted(page)
    outlined = group.evaluate(sides)
    assert len(set(outlined[:4])) == 1 and outlined[0] != "rgba(0, 0, 0, 0)"
    assert outlined[4:] == [top_width, left_width]
    after = group.locator("label, legend").evaluate_all(PLACES)
    # Under a pixel: Firefox adds float noise as scrolling changes.
    assert len(after) == len(places)
    assert all(abs(new - old) < 0.75 for new, old in zip(after, places, strict=True))
    page.locator(f"#financial-option-{OTHER}").check()
    page.get_by_label("Details for I will share another way").fill("Stock")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_label("Details for I will share another way").blur()
    at_end(page)
    assert axe_violations(page, axe_source) == []


def test_financial_records_notices_are_family_notices(page, component_origin):
    """Unavailable records and a refresh are notices with their icons."""
    form = financial_form(available=False)
    form["financial"]["refreshed"] = True
    prepare(page, component_origin, form=form)
    panel = show(page, page.locator("#financial-section"))
    unavailable = panel.locator(".notice.notice-info")
    # No history sentence is shown, so no "all of" (#3089).
    expect(unavailable).to_have_text(
        "We can't show your giving history right now. You can still make your pledge."
    )
    expect(unavailable.locator("svg.icon use")).to_have_attribute(
        "href", re.compile("#i-info$")
    )
    changed = panel.locator(".notice.notice-warning")
    expect(changed).to_have_text(
        "Financial records or choices changed. Review the updated information "
        "before submitting again."
    )
    expect(changed.locator("svg.icon use")).to_have_attribute(
        "href", re.compile("#i-warning$")
    )
    page.get_by_label("Annual pledge in dollars").fill("0")
    assert review(page)
    financial = page.locator(".review-panel").filter(
        has=page.get_by_role("heading", name="Financial stewardship")
    )
    expect(financial.locator(".notice.notice-warning")).to_have_count(1)
    # A zero pledge has no share methods and draws no empty list.
    expect(financial.locator("ul")).to_have_count(0)


def test_a_missing_prior_pledge_shows_part_of_the_history(page, component_origin):
    """With only the prior pledge missing, the history sentence still shows,
    so the notice says "all of" your giving history (#3089)."""
    form = financial_form()
    form["financial"]["pledge"]["available"] = False
    prepare(page, component_origin, form=form)
    panel = show(page, page.locator("#financial-section"))
    expect(panel.get_by_text("you have contributed", exact=False)).to_be_visible()
    expect(panel.locator(".notice.notice-info")).to_have_text(
        "We can't show all of your giving history right now. You can still make "
        "your pledge."
    )


@pytest.mark.parametrize("width", [320, 1366])
def test_thank_you_says_so_in_a_success_notice(
    page, component_origin, axe_source, width
):
    """The heading, a success notice with its tick, then the parish's words."""
    page.set_viewport_size({"width": width, "height": 844})
    form = paged_form()
    form["content"]["thank_you"] = "<h2>God bless you</h2><p>Thank you.</p>"
    prepare(
        page,
        component_origin,
        form=form,
        submit=lambda route: route.fulfill(json={"accepted": True}),
    )
    pledge(page, "0")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    heading = page.get_by_role("heading", name="Thank you!", level=1)
    expect(heading).to_be_focused()
    done = page.locator(".notice.notice-success.family-thanks")
    expect(done).to_have_text("Your response was submitted. You are now signed out.")
    expect(done.locator("svg.icon use")).to_have_attribute("href", re.compile("#i-ok$"))
    order = page.locator("#family-flow > *").evaluate_all(
        "nodes => nodes.map((n) => n.tagName + (n.className ? '.' + n.className : ''))"
    )
    assert order[0] == "H1.fam-subject" and "family-thanks" in order[1]
    assert order[2] == "DIV.content-block"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("at", [None, "not a time"])
def test_last_submitted_falls_back_to_the_servers_words(page, component_origin, at):
    """Without a readable instant, the campaign-zone words stand (#2681)."""
    form = paged_form()
    form["last_submitted_at"] = at
    form["last_submitted_display"] = "September 28, 2026 at 7:15 AM EDT"
    prepare(page, component_origin, form=form)
    expect(page.locator(".family-submitted")).to_contain_text(
        "You last submitted your renewal on September 28, 2026 at 7:15 AM EDT. "
    )
