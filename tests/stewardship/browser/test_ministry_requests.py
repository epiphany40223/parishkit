"""Ministry requests (#1133): the review worklist (#1684) with its By Ministry
counts, across engines and widths. A Ministry leader's page has no By
Ministry (#2395)."""

import pytest
from django.urls import reverse

from .followup_components import (
    CONTACT_LINES,
    COUNTED,
    GATED_REQUESTS,
    HUB,
    LEADER,
    NO_CONTACTS,
    REQUESTS,
    SEARCHED,
    TESTING,
    TESTING_ITEM,
)
from .review_wizard_components import MINISTRY_PATH
from .test_campaign_comparison import COLLISIONS
from .test_charts import assert_clean, watch
from .test_response_dashboard import FITTED
from .test_review_wizard_names import larger_text
from .waits import eventually, has_text, painted, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
AXE = """async () => (await axe.run(document, {
  runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(({id,impact}) => ({id,impact}))"""
JOINS = "51 join requests for Example <Ministry>"


def open_by_ministry(page):
    """Open the By Ministry disclosure, which starts closed (#1653) unless
    this browser remembers it open from an earlier visit."""
    if not page.locator("details.by-ministry").evaluate("panel => panel.open"):
        page.locator("details.by-ministry > summary").click()
    visible(page.locator("#by-ministry"))


@pytest.mark.parametrize("width", [320, 1280])
def test_ministry_requests_fit_the_window_and_pass_axe(
    page, component_origin, axe_source, width
):
    """Staff's page, a one-Ministry leader's and the gated page fit the
    window with no sideways page scroll and no accessibility violation."""
    page.set_viewport_size({"width": width, "height": 900})
    for path in (REQUESTS, LEADER, GATED_REQUESTS):
        page.goto(component_origin + path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert page.evaluate(AXE) == [], path


@pytest.mark.parametrize("width", [320, 1280])
def test_testing_requests_show_a_leader_only_published_details(
    page, component_origin, axe_source, width
):
    """#3151: a Testing rehearsal's requests, as a Ministry leader sees and
    decides them under the shared notice, with one line where the contact
    details are saying unpublished ones aren't shown: under the list's
    notice and in a request page's Contact details. Both pages fit a 320 px
    phone and are accessible, and the export is offered as in Production."""
    page.set_viewport_size({"width": width, "height": 900})
    words = "Contact details the Member hasn't published aren't shown in Testing."
    for path, within in ((TESTING, "#table"), (TESTING_ITEM, "#followup-contact")):
        page.goto(component_origin + path)
        notice = page.locator("[data-testing-answers]")
        visible(notice)
        line = page.locator("[data-testing-contacts]")
        assert line.count() == 1
        has_text(page.locator(f"{within} [data-testing-contacts]"), words)
        assert "Not published" in page.locator(within).inner_text()
        for shown in (notice, line):
            box = shown.bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert page.evaluate(AXE) == [], path
    assert page.locator("#followup-save").is_enabled()
    page.goto(component_origin + TESTING)
    assert page.locator("[data-row-action]").count() > 0
    # The export is offered as in Production (its file is marked Testing).
    buttons = page.locator("#followup-export-buttons button")
    assert buttons.count() == 3
    for button in buttons.all():
        assert button.is_enabled()


# The first row's Member cell (#2398): the cell's box, the DUID line's and
# each contact line's, its links, and how many phone numbers (or their
# extensions, which may go to a line of their own) wrap.
MEMBER_CELL = """() => {
  const cell = document.querySelector('#table tbody tr th[scope=row]');
  const box = (node) => node.getBoundingClientRect();
  const duid = cell.querySelector('.cell-detail');
  const block = cell.querySelector('.member-contact');
  const lines = [...cell.querySelectorAll('.contact-line')];
  return {
    cell: box(cell).toJSON(), duid: box(duid).toJSON(),
    block: block && box(block).width,
    lines: lines.map((line) => ({text: line.textContent, ...box(line).toJSON()})),
    links: [...cell.querySelectorAll('.member-contact a')].map((link) =>
      [link.textContent, link.getAttribute('href')]),
    clamped: cell.querySelector('.name-clamp').textContent,
    wrapped: [...cell.querySelectorAll('a[href^="tel:"] .nowrap')].filter((link) =>
      new Set([...link.getClientRects()].map((rect) => Math.round(rect.top))).size > 1)
      .length,
    box: (() => {
      const scroll = document.querySelector('.worklist-table .table-scroll');
      return scroll.scrollWidth <= scroll.clientWidth + 1;
    })(),
  };
}"""


@pytest.mark.parametrize("width", [320, 390, 1280, 1366])
def test_the_member_cell_lists_the_members_contacts(page, component_origin, width):
    """Under the Member's name and DUID, in the same cell (#2398): Staff see
    the email as a mail link and the phones, mobile first, each labelled
    and a call link on one line; a leader sees the email Not published.
    The lines stay inside the cell, no wider than 12.5rem (the width they
    take where a laptop's table has room, so a typical line fits on one
    line), the name's clamp holds the name alone, and nothing scrolls
    sideways, neither the page nor the table's box."""
    page.set_viewport_size({"width": width, "height": 900})
    for path, links in (
        (
            CONTACT_LINES,
            [
                [
                    "maximilian.bartholomew-fitzgerald@example.org",
                    "mailto:maximilian.bartholomew-fitzgerald@example.org",
                ],
                ["+1 (502) 555-0123", "tel:+15025550123"],
                ["+1 (502) 555-0100", "tel:+15025550100"],
                ["+1 (502) 555-0199 ext. 12", "tel:+15025550199;ext=12"],
            ],
        ),
        (
            LEADER,
            [
                ["+1 (502) 555-0123", "tel:+15025550123"],
                ["+1 (502) 555-0100", "tel:+15025550100"],
                ["+1 (502) 555-0199 ext. 12", "tel:+15025550199;ext=12"],
            ],
        ),
    ):
        page.goto(component_origin + path)
        page.evaluate("document.fonts.ready")
        cell = page.evaluate(MEMBER_CELL)
        assert cell["links"] == links, (path, width)
        texts = [line["text"] for line in cell["lines"]]
        assert texts[1:] == [
            "Mobile: +1 (502) 555-0123",
            "Home: +1 (502) 555-0100",
            "Work: +1 (502) 555-0199 ext. 12",
        ], (path, width)
        assert texts[0] == (
            "Email: Not published"
            if path == LEADER
            else "Email: maximilian.bartholomew-fitzgerald@example.org"
        )
        assert cell["clamped"] == "Example <Member>"
        assert cell["wrapped"] == 0, (path, width)
        assert cell["block"] <= 12.5 * 16 + 0.5 or width < 900, (path, width, cell)
        assert cell["lines"][0]["top"] >= cell["duid"]["bottom"] - 0.5
        for line in cell["lines"]:
            assert line["right"] <= cell["cell"]["right"] + 0.5, (path, width, line)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert cell["box"], (path, width)


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    "path",
    [CONTACT_LINES, "/followup-item-leave", MINISTRY_PATH],
    ids=["worklist", "request", "one-at-a-time"],
)
def test_contact_links_are_a_tap_apart(page, component_origin, path, width):
    """Wherever the shared component draws a Member's email and phones, each
    link's press area is at least 24 px high, starts at least 24 px below the
    one before it and never covers it, a long address that wraps included
    (UI-A-004, #3485). axe leaves out a link drawn inline in text, as these
    were, so it never reported them."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    links = page.locator(".contact-line a").evaluate_all(
        """links => links.map(link => {
          const {top, bottom, height} = link.getBoundingClientRect();
          return {text: link.textContent, top, bottom, height};
        })"""
    )
    assert len(links) >= 2
    assert min(link["height"] for link in links) >= 23.95, links
    for upper, lower in zip(links, links[1:], strict=False):
        assert lower["top"] - upper["top"] >= 23.95, (upper, lower)
        assert lower["top"] >= upper["bottom"] - 0.05, (upper, lower)


def test_a_long_email_never_widens_review_one_at_a_time(page, component_origin):
    """At twice the text size on a 390 px phone, the long email in Review one
    at a time's Contact details breaks inside its line, as it does on the
    other two pages, so the page never scrolls sideways (WCAG 1.4.4, 1.4.10;
    #3485). Without the break, "maximilian.bartholomew-" alone is wider than
    the line."""
    larger_text(page, "200%")
    page.set_viewport_size({"width": 390, "height": 900})
    page.goto(component_origin + MINISTRY_PATH)
    email = page.locator("[data-review-contact] a[href^='mailto:']")
    visible(email)
    box = email.bounding_box()
    assert box["x"] + box["width"] <= 390, box
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [320, 1366])
def test_a_member_with_no_email_or_phone_says_so(
    page, component_origin, axe_source, width
):
    """A Member with neither an email nor a phone gets one muted line, "No
    email or phone given", under the DUID, in the muted colour of a line's
    kind (the Administrator, #2414); the next Member's Email: Not published
    is unchanged. Nothing scrolls sideways, and axe passes."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + NO_CONTACTS)
    cell = page.evaluate(MEMBER_CELL)
    assert [line["text"] for line in cell["lines"]] == ["No email or phone given"]
    assert cell["links"] == []
    assert cell["lines"][0]["top"] >= cell["duid"]["bottom"] - 0.5
    assert cell["lines"][0]["right"] <= cell["cell"]["right"] + 0.5
    none = page.locator("#table tbody tr").first.locator(".contact-none")
    kind = page.locator("#table tbody tr").nth(1).locator(".contact-kind").first
    assert kind.inner_text() == "Email:"
    assert "Not published" in page.locator("#table tbody tr").nth(1).inner_text()
    colour = "node => getComputedStyle(node).color"
    assert none.evaluate(colour) == kind.evaluate(colour)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


def test_by_ministry_marks_for_staff_and_none_for_a_leader(page, component_origin):
    """Staff see a By Ministry table with each Ministry's ParishSoft and
    campaign marks (#1133, #1135); a zero count is plain text. A Ministry
    leader's page has no By Ministry, so neither mark (#2395), and the
    worklist follows the page header."""
    page.goto(component_origin + REQUESTS)
    open_by_ministry(page)
    section = page.locator("#by-ministry")
    rows = section.locator("tbody tr")
    assert rows.count() == 4
    assert "Not in ParishSoft" in rows.first.inner_text()
    assert "Removed from this campaign" in rows.nth(1).inner_text()
    link = section.get_by_role("link", name=JOINS)
    assert link.get_attribute("href") == COUNTED + "#table"
    # Example has no leave request and Another Ministry nothing to review.
    assert section.get_by_role("link", name="0 leave requests for").count() == 0
    assert section.get_by_role("link").count() == 4
    page.goto(component_origin + LEADER)
    assert page.locator("details.by-ministry, #by-ministry").count() == 0
    assert page.locator(".heading-row").count() == 0


def test_leaders_column_shows_each_ministrys_status_to_staff_only(
    page, component_origin
):
    """Staff's By Ministry ends with Leaders: a status indicator per Ministry
    (word and icon: Working, neutral or Warning), one line high, never a link; the
    help topic explains it. A Ministry leader gets neither (#1594)."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + REQUESTS)
    open_by_ministry(page)
    section = page.locator("#by-ministry")
    headers = section.locator("thead th")
    assert headers.last.inner_text() == "Leaders"
    cells = section.locator("tbody tr td:last-child .leader-status")
    assert cells.count() == 4
    assert [cells.nth(i).inner_text().strip() for i in range(4)] == [
        "2 signed in",
        "No leader",
        "No user yet",
        "Not signed in yet",
    ]
    assert "status-working" in cells.first.get_attribute("class")
    # No leader is a plain fact; what somebody can act on warns (#4239).
    assert "status-neutral" in cells.nth(1).get_attribute("class")
    for index in (2, 3):
        assert "status-warning" in cells.nth(index).get_attribute("class")
    # The icon differs in shape per state and is hidden from assistive
    # technology: the word carries the state.
    assert cells.first.locator("svg.level-icon-ok[aria-hidden=true]").count() == 1
    assert cells.nth(1).locator("svg.icon[aria-hidden=true]").count() == 1
    assert cells.nth(2).locator("svg.level-icon-warning[aria-hidden=true]").count() == 1
    assert section.locator("tbody .leader-status a").count() == 0
    # One line, so the row keeps the height of its counts.
    # The longest words (No user yet, Not signed in yet) stay one line and
    # fit the page at 320 pixels as well.
    for width in (1280, 320):
        page.set_viewport_size({"width": width, "height": 900})
        for index in range(4):
            cell = cells.nth(index).bounding_box()
            row = section.locator("tbody tr").nth(index).bounding_box()
            assert cell["height"] < 2 * 16 and cell["height"] <= row["height"]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(component_origin + LEADER)
    assert page.locator("#by-ministry, .leader-status").count() == 0


def test_a_count_filters_the_table_in_place(page, component_origin):
    """A By Ministry count applies its Ministry and request to the table
    with no reload, no jump and no layout shift; the filter bar then shows
    them, focus stays on the count and the address names the view (#1133)."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1280, "height": 700})
    errors = watch(page)
    page.goto(component_origin + REQUESTS)
    open_by_ministry(page)
    page.evaluate("window.__requestsMarker = 1")
    link = page.locator("#by-ministry").get_by_role("link", name=JOINS)
    # Scroll the page as a reader would, the count still in view (it now
    # starts near the top, #1653): the page must keep that place.
    page.mouse.move(640, 350)
    page.mouse.wheel(0, max(link.bounding_box()["y"] - 350, 120))
    eventually(page, "() => window.scrollY > 0")
    # Linux WebKit animates the wheel: measure where the scroll lands,
    # not its first frame.
    painted(page)
    scrolled = page.evaluate("window.scrollY")
    before = link.bounding_box()
    apply = page.get_by_role("button", name="Apply filters").bounding_box()
    link.click()
    expect(page.locator("#table tbody tr")).to_have_count(1)
    expect(page.get_by_label("Request", exact=True)).to_have_value("join")
    expect(page.get_by_label("Stage", exact=True)).to_have_value("all")
    expect(page.get_by_label("Ministry", exact=True)).to_have_value("9")
    expect(page.get_by_label("Search Member or Ministry name")).to_have_value("")
    assert page.evaluate("window.__requestsMarker") == 1
    assert page.url.endswith(COUNTED + "#table")
    # Focus stays on the count, found again in the redrawn By Ministry.
    eventually(
        page,
        "() => document.activeElement?.dataset.inPlace === 'count-9-joining'",
    )
    eventually(page, FITTED)
    assert abs(page.evaluate("window.scrollY") - scrolled) < 2
    after = page.locator("#by-ministry").get_by_role("link", name=JOINS)
    assert abs(after.bounding_box()["y"] - before["y"]) < 2
    moved = page.get_by_role("button", name="Apply filters").bounding_box()
    assert abs(moved["y"] - apply["y"]) < 2
    assert_clean(page, errors)


def test_applied_filters_redraw_the_worklist_in_place(page, component_origin):
    """Apply filters swaps in the worklist's rows and Stage counts without a
    reload, and By Ministry above does not move (#1133, #1684)."""
    from playwright.sync_api import expect

    errors = watch(page)
    answer = page.request.get(component_origin + SEARCHED).text()
    page.goto(component_origin + REQUESTS)
    open_by_ministry(page)
    expect(page.locator("#table tbody tr")).to_have_count(2)
    page.evaluate("window.__requestsMarker = 1")
    where = (
        "() => document.querySelector('#by-ministry')"
        ".getBoundingClientRect().top + scrollY"
    )
    held = page.evaluate(where)
    page.route(
        "**" + reverse("admin:ministry_report"),
        lambda route: route.fulfill(body=answer, content_type="text/html"),
    )
    page.get_by_role("button", name="Apply filters").click()
    expect(page.locator("#table tbody tr")).to_have_count(1)
    expect(page.get_by_label("Stage", exact=True).locator("option").first).to_have_text(
        "To review (1)"
    )
    assert page.evaluate("window.__requestsMarker") == 1
    assert abs(page.evaluate(where) - held) < 2
    assert_clean(page, errors)


def test_the_worklist_has_no_totals_or_chart(page, component_origin):
    """The Join and Leave requests tiles and the Follow-up progress chart are
    gone (#1676, folded into #1684): nothing sits between the worklist's
    filters and its table, at a phone or a desktop width, and the page draws
    no chart."""
    errors = watch(page)
    for width in (320, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(component_origin + REQUESTS)
        assert page.locator("#ministry-totals, .stat-tile, [data-chart]").count() == 0
        between = page.evaluate(
            """() => {
                const filters = document.querySelector("#table-filters");
                const table = document.querySelector("#table");
                let node = filters.nextElementSibling, found = [];
                while (node && node !== table) {
                    // The reserved notice line sits there (R38 finding 10).
                    if (!node.matches(".worklist-notice")) found.push(node.tagName);
                    node = node.nextElementSibling;
                }
                return found;
            }"""
        )
        assert between == []
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.evaluate(COLLISIONS) == []
    assert_clean(page, errors)


@pytest.mark.parametrize(
    ("path", "hub"), [(REQUESTS, True), (LEADER, False)], ids=["staff", "leader"]
)
def test_member_opens_the_hub_and_ministry_the_request(
    page, component_origin, path, hub
):
    """A Member's name opens the Family hub for Staff and plain text for a
    Ministry leader; the Ministry opens the request's page for both (R38
    finding 13). The cell's other links are the Member's mail and call
    links (#2398)."""
    page.goto(component_origin + path)
    first = page.locator("#table tbody tr").first
    name = first.locator("th[scope=row]").locator(
        "a:not([href^='mailto:']):not([href^='tel:'])"
    )
    if hub:
        assert name.get_attribute("href") == HUB
    else:
        assert name.count() == 0
    ministry = first.locator("td a[href*='/follow-up/']")
    assert ministry.count() == 1
