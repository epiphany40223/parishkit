"""Review one at a time's start page, run pages and card (#2123)."""

import pytest

from parishkit.stewardship.reports.review_wizard_views import page_url
from parishkit.stewardship.web.review_worklist import STALE

from .conftest import NOW
from .review_wizard_components import (
    ACCEPTED_PATH,
    BACK_PATH,
    DECEASED,
    FOCUS_PATH,
    GREYED_CARD_PATH,
    GREYED_REASON,
    LEADER_START_PATH,
    MEMBER_ACCEPTED_PATH,
    MINISTRY_ALONE_PATH,
    MINISTRY_JOINED_PATH,
    MINISTRY_LEADER_PATH,
    MINISTRY_PATH,
    MINISTRY_REPLACED_PATH,
    NEW_MEMBER_ACCEPTED_PATH,
    NEW_MEMBER_HELD_PATH,
    NO_CARD_PATH,
    NOT_LISTED_PATH,
    PAGE_PATHS,
    PLEDGE_EDITED_PATH,
    PLEDGE_PATH,
    RUN,
    SETTLED_PATH,
    SINGLE_START_PATH,
    START_PATH,
)
from .review_work_components import HOME_PATH, PATH
from .test_charts import assert_clean, watch
from .test_family_response import expect
from .test_review_wizard_names import larger_text
from .test_table_sorting import MARK, MARKED
from .timeline_components import HUB_NEW_MEMBER, HUB_NEW_MEMBER_HELD
from .waits import (
    eventually,
    focused,
    has_attribute,
    has_text,
    hidden,
    painted,
    recorded,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
AXE = """async () => (await axe.run(document, {
  runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(({id,impact}) => ({id,impact}))"""
# Each navigation control's box, by row and slot, to compare across pages.
SLOTS = """() => Object.fromEntries([...document.querySelectorAll(
  '[data-review-nav] [data-nav-slot]')].map(slot => {
    const row = slot.closest('[data-review-nav]').dataset.reviewNav;
    const box = slot.getBoundingClientRect();
    return [row + ':' + slot.dataset.navSlot,
      [Math.round(box.x), Math.round(box.y), Math.round(box.width)]];
  }))"""
# Each row's Finish button box, to compare across pages (R52 Part W).
FINISH = """() => Object.fromEntries([...document.querySelectorAll(
  '[data-review-nav] [data-review-move="finish"]')].map(button => {
    const box = button.getBoundingClientRect();
    return [button.closest('[data-review-nav]').dataset.reviewNav,
      [Math.round(box.x), Math.round(box.y), Math.round(box.width),
       Math.round(box.height)]];
  }))"""
# The Review work split's parts, each its box as {x, y, width, height,
# bottom, right}, or null when it is not drawn (review-work-split.html).
SPLIT = """() => Object.fromEntries(Object.entries({
  split: '.review-work-split', pane: '[data-review-wizard-card]',
  text: '.review-work-wizard-text',
  action: '[data-review-wizard-card] > .button, [data-review-wizard-reason]',
  or: '.review-work-or', tables: '[data-review-work-tables]',
  heading: '#review-work-heading',
}).map(([name, selector]) => {
  const el = document.querySelector(selector);
  if (!el) return [name, null];
  const {x, y, width, height, bottom, right} = el.getBoundingClientRect();
  return [name, {x, y, width, height, bottom, right}];
}))"""


def assert_side_by_side(parts):
    """The pane, the "or" rule and the tables sit in one row, top-aligned;
    the rule is as tall as the tables, the pane only as tall as what it
    holds (#3418). The pane is 13rem wide, or as wide as its button's label
    on one line needs where a font draws it wider, its text at its top and
    its button (or reason) right under the text, where the pane ends."""
    pane, rule, tables, text, action = (
        parts[name] for name in ("pane", "or", "tables", "text", "action")
    )
    assert pane["right"] < rule["x"] < rule["right"] < tables["x"]
    assert pane["y"] == rule["y"] == tables["y"]
    assert rule["height"] == tables["height"]
    assert pane["height"] < tables["height"]
    # 1px border and 1rem padding each side around the widest part.
    assert abs(pane["width"] - max(13 * 16, action["width"] + 34)) <= 1
    # 1px border and 1rem padding: the label and help sit at the top, the
    # button (or reason) .75rem under them, and the pane ends after it.
    assert round(text["y"] - pane["y"]) == 17
    assert abs(action["y"] - text["bottom"] - 12) <= 0.5
    assert round(pane["bottom"] - action["bottom"]) == 17


def visible_names(page):
    """The name of every enabled, shown form control of the start form."""
    return page.locator("#review-wizard-start").evaluate(
        """form => [...form.elements].filter(el => el.name && !el.disabled
          && el.offsetParent !== null).map(el => el.name)"""
    )


@pytest.mark.parametrize("width", [320, 1366])
def test_start_page_choices_show_only_the_chosen_streams_filters(
    page, component_origin, axe_source, width
):
    """The stream and the mode show their own filters in place, and only the
    shown ones are sent; Basic's search says what it matches, per stream; a
    greyed stream says why; no runs are listed (R52 Part W); nothing scrolls
    sideways on a phone."""
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(component_origin + START_PATH)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    expect(page.get_by_role("heading", level=1)).to_have_text("Review one at a time")
    expect(page.get_by_role("table")).to_have_count(0)
    expect(page.get_by_text("Unfinished reviews")).to_have_count(0)
    expect(page.locator("#review-sort option").first).to_have_text("Last name (A–Z)")
    # Basic's help, under the search and naming it, is the stream's own.
    search = page.locator("#census-basic-search")
    expect(search).to_have_accessible_description(
        "Family name, a Member's name, or the Family DUID. Leave blank for every "
        "waiting change."
    )
    pledges = page.get_by_role("radio", name="Pledges")
    expect(pledges).to_be_disabled()
    expect(page.get_by_text("Pledges: This campaign does not include")).to_be_visible()
    # The wizard's own stream order: Additional information last (R52 Part W2).
    assert page.locator("#review-stream label").all_text_contents() == [
        "Census changes",
        "Ministry requests",
        "Pledges",
        "Limitations",
        "Additional information",
    ]
    # Census changes, Basic: one name search.
    expect(page.get_by_role("radio", name="Census changes")).to_be_checked()
    assert sorted(set(visible_names(page))) == [
        "mode",
        "search",
        "sort",
        "start",
        "stream",
    ]
    # Advanced: the Stage, Waiting first, and Census changes' own filters.
    page.get_by_role("radio", name="Advanced").check()
    stage = page.locator("#census-stage")
    expect(stage).to_be_visible()
    assert stage.locator("option").first.text_content() == "Waiting"
    assert sorted(set(visible_names(page))) == [
        "kind",
        "mode",
        "route",
        "search",
        "sort",
        "stage",
        "start",
        "stream",
    ]
    # Another stream redraws the filters in place with its own.
    page.get_by_role("radio", name="Ministry requests").check()
    expect(page.locator("#census-stage")).to_be_hidden()
    expect(page.locator("#filter-ministry")).to_be_visible()
    assert "members" in visible_names(page)
    expect(page.get_by_role("button", name="Start")).to_be_enabled()
    page.get_by_role("radio", name="Basic").check()
    expect(page.locator("#ministry-basic-search-help")).to_have_text(
        "Member's name or the Ministry. Leave blank for every waiting request."
    )
    expect(page.locator("#census-basic-search-help")).to_be_hidden()


def test_a_leaders_start_page_names_no_stream_and_sorts_under_advanced(
    page, component_origin, axe_source
):
    """A Ministry leader's start page has no stream line and its Sort shows
    (and is sent) only under Advanced; Staff offered one stream still see
    it named and the Sort in Basic (#2397)."""
    page.set_viewport_size({"width": 1366, "height": 800})
    page.goto(component_origin + LEADER_START_PATH)
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    expect(page.get_by_text("Stream:")).to_have_count(0)
    expect(page.locator("#review-sort")).to_be_hidden()
    assert sorted(set(visible_names(page))) == ["mode", "search", "start"]
    page.get_by_role("radio", name="Advanced").check()
    expect(page.locator("#review-sort")).to_be_visible()
    assert "sort" in visible_names(page)
    # The leader's Ministry filters: no Members choice (Staff's).
    assert "members" not in visible_names(page)
    page.get_by_role("radio", name="Basic").check()
    expect(page.locator("#review-sort")).to_be_hidden()
    page.goto(component_origin + SINGLE_START_PATH)
    expect(page.get_by_text("Stream: Ministry requests")).to_be_visible()
    expect(page.locator("#review-sort")).to_be_visible()


@pytest.mark.parametrize("width", [320, 1366])
def test_the_navigation_rows_keep_their_place_on_every_page(
    page, component_origin, axe_source, width
):
    """Previous, Finish and Next sit in the same spots on a Family page, a
    Member page and the last page (a New Member's), whose sections differ in
    height, in both rows, on a phone and a desktop; page 1 keeps Previous's
    slot empty, the last page keeps Next's empty and Finish stays in the
    middle, at the same box on all three pages (R52 Part W); the bottom row is at
    the bottom of the screen, with the site footer hidden (#2354); every page
    passes axe and scrolls no wider than the screen."""
    page.set_viewport_size({"width": width, "height": 700})
    found, heights, finishes = [], set(), []
    for path in PAGE_PATHS:
        page.goto(component_origin + path)
        found.append(page.evaluate(SLOTS))
        finishes.append(page.evaluate(FINISH))
        heights.add(page.locator("#review-section").bounding_box()["height"])
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        # The site footer is in the layout but hidden, so the bottom row
        # stays at the screen's bottom (#2354).
        expect(page.locator("footer.site-footer")).to_have_count(1)
        expect(page.locator("footer.site-footer")).to_be_hidden()
        page.evaluate(axe_source)
        assert page.evaluate(AXE) == [], path
    # The pages' sections differ in height, so equal spots mean something.
    assert len(heights) == len(PAGE_PATHS), heights

    # Finish: one button per row, at the same box on the first, a middle
    # and the last page, and centred in its row.
    assert all(sorted(f) == ["bottom", "top"] for f in finishes), finishes
    assert finishes[0] == finishes[1] == finishes[2], finishes
    for row in ("top", "bottom"):
        bar = page.locator(f'[data-review-nav="{row}"] .review-wizard-actions')
        left = bar.bounding_box()
        x, _y, w, _h = finishes[2][row]
        assert abs((x + w / 2) - (left["x"] + left["width"] / 2)) <= 1, row

    # Every control's spot, wherever its slot shows one: Finish on every
    # page, Next on the first two, Previous on the last two.
    def spot(slots, name):
        """A slot's (x, y), ignoring its width (an empty slot has none)."""
        return slots[name][:2]

    for row in ("top", "bottom"):
        # The Next slot is right-aligned: Next ends at the same spot.
        ends = {
            (f[f"{row}:next"][0] + f[f"{row}:next"][2], f[f"{row}:next"][1])
            for f in found[:2]
        }
        assert len(ends) == 1, (row, ends)
        assert len({tuple(spot(f, f"{row}:action")) for f in found}) == 1, row
        assert spot(found[1], f"{row}:back") == spot(found[2], f"{row}:back")
    first, middle, last = (component_origin + path for path in PAGE_PATHS)
    page.goto(first)
    top = page.locator('[data-review-nav="top"]')
    expect(top.get_by_role("button", name="Previous")).to_have_count(0)
    expect(top.get_by_role("button", name="Finish")).to_be_visible()
    expect(top.get_by_role("button", name="Next")).to_be_visible()
    expect(top.locator("[data-review-progress]")).to_have_text("Family 1 of 1")
    # The header: the Family's line, the second line's place kept empty.
    heading = page.locator("[data-review-heading]")
    expect(heading).to_have_text(
        "Family: Squyres, Jeff and Tracy (DUID 4123, envelope 312)"
    )
    # (The fixture has no signed-in request, so its Family name is plain
    # text; the database tests check the hub link.)
    expect(page.locator("[data-review-family]")).to_have_text("")
    bottom = page.locator('[data-review-nav="bottom"]').bounding_box()
    assert abs(bottom["y"] + bottom["height"] - 700) <= 1
    # At the page's end too: nothing under the row (no footer, no room)
    # lifts it off the screen's bottom (#2354, #2662).
    assert page.evaluate("document.documentElement.scrollHeight > innerHeight")
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    eventually(
        page,
        "Math.round(innerHeight - document.querySelector("
        "'[data-review-nav=\"bottom\"]').getBoundingClientRect().bottom)",
        0,
    )
    page.goto(last)
    top = page.locator('[data-review-nav="top"]')
    expect(top.get_by_role("button", name="Next")).to_have_count(0)
    expect(top.get_by_role("button", name="Finish")).to_have_count(1)
    # Finish stays in the middle slot; Next's slot is kept, empty.
    expect(
        top.locator('[data-nav-slot="action"] [data-review-move="finish"]')
    ).to_have_count(1)
    expect(top.locator('[data-nav-slot="next"]')).to_be_empty()
    # A Member page's heading is the Member (#2397), a New Member with the
    # hub's badge and no DUID; the Family is the line under it.
    member = page.locator("[data-review-heading]")
    expect(member).to_contain_text("New Member")
    expect(member).not_to_contain_text("DUID")
    expect(page.locator("[data-review-family]")).to_have_text(
        "Family: Squyres, Jeff and Tracy (DUID 4123)"
    )
    expect(page.locator("#review-section")).to_contain_text("Adding this Member:")
    page.goto(middle)
    member = page.locator("[data-review-heading]")
    expect(member).to_have_text("Member: Squyres, Jeff (DUID 77001)")
    # No envelope: the parenthetical names the DUID alone.
    expect(page.locator("[data-review-family]")).to_have_text(
        "Family: Squyres, Jeff and Tracy (DUID 4123)"
    )
    expect(member.get_by_role("link", name="Squyres, Jeff")).to_have_attribute(
        "href",
        "/admin/reports/families/00000000-0000-0000-0000-000000000007/?tab=member-2",
    )
    expect(page.get_by_role("heading", level=1)).to_contain_text("Member: ")
    # Only the Family's place: no "Member 1 of 2" suffix (R52 Part W).
    expect(page).to_have_title("Review one at a time: Census changes, Family 1 of 1")


def test_phone_rows_stay_one_line(page, component_origin, axe_source):
    """On a phone the three slots stay on one line, so the last page (Finish
    in the middle, Next's slot empty) is no shorter, and the page passes axe."""
    page.set_viewport_size({"width": 320, "height": 640})
    heights = []
    for path in PAGE_PATHS:
        page.goto(component_origin + path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        heights.append(page.locator('[data-review-nav="top"]').bounding_box()["height"])
    assert heights[0] == heights[1] == heights[2]
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


# How many of the Contact details' phone numbers (or their extensions,
# which may go to a line of their own) wrap onto a second line.
WRAPPED_CALLS = """() => [...document.querySelectorAll(
  '[data-review-contact] a[href^="tel:"] .nowrap')].filter((link) => new Set(
    [...link.getClientRects()].map((rect) => Math.round(rect.top))).size > 1).length"""


@pytest.mark.parametrize("width", [320, 1280])
def test_a_ministry_page_shows_the_members_contact_details(
    page, component_origin, axe_source, width
):
    """A Ministry requests page's Contact details (#2398), above the
    requests: Staff see the email as a mail link and the phones, mobile
    first, as call links; a leader sees the email Not published. The long
    email wraps inside a phone's width, no phone number wraps, nothing
    scrolls sideways and the page passes axe."""
    page.set_viewport_size({"width": width, "height": 800})
    for path, first in (
        (MINISTRY_PATH, "Email: maximilian.bartholomew-fitzgerald@example.org"),
        (MINISTRY_LEADER_PATH, "Email: Not published"),
    ):
        page.goto(component_origin + path)
        block = page.locator("[data-review-contact]")
        visible(block.get_by_role("heading", name="Contact details"))
        lines = block.locator(".contact-line")
        assert lines.all_inner_texts() == [
            first,
            "Mobile: +1 (502) 555-0123",
            "Home: +1 (502) 555-0100",
            "Work: +1 (502) 555-0199 ext. 12",
        ], path
        assert block.locator("a[href^='mailto:']").count() == (path == MINISTRY_PATH)
        assert block.locator("a[href^='tel:']").count() == 3
        # The block comes before the requests' table.
        table = page.locator("#review-ministry-ministry-caption")
        assert block.bounding_box()["y"] < table.bounding_box()["y"]
        assert page.evaluate(WRAPPED_CALLS) == 0, path
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert page.evaluate(AXE) == [], path


@pytest.mark.parametrize("path", [HOME_PATH, PATH])
def test_review_work_puts_one_at_a_time_beside_the_tables(
    page, component_origin, axe_source, path
):
    """At 1280px with the menu open (R52 Part W), Home's Review work panel and
    My review work put the One at a time pane, then "or", then the In bulk
    stream groups side by side, below the heading with a gap; the pane's
    button is the portal's primary button, right below its text; the
    "or" is hidden from screen readers; the page passes axe."""
    page.set_viewport_size({"width": 1280, "height": 768})
    page.goto(component_origin + path)
    page.evaluate("document.fonts.ready.then(() => true)")
    parts = page.evaluate(SPLIT)
    assert_side_by_side(parts)
    if parts["heading"]:
        # Home: the row starts below the Review work heading, with a gap.
        assert parts["pane"]["y"] - parts["heading"]["bottom"] >= 8
    pane = page.locator("[data-review-wizard-card]")
    expect(pane).to_contain_text("One at a time")
    expect(pane.locator(".review-work-wizard-help")).to_have_text(
        "Every stream's waiting items, one Family or Member per page."
    )
    link = pane.get_by_role("link", name="Review one at a time")
    expect(link).to_have_class("button btn btn-primary")
    expect(link).to_have_attribute("href", "/admin/reports/review/")
    expect(page.locator(".review-work-or")).to_have_attribute("aria-hidden", "true")
    # The separator reads "or" as drawn: sentence case, no extra spacing
    # (the Administrator, 2026-12-09); innerText applies text-transform.
    assert page.evaluate(
        """() => [...document.querySelectorAll('.review-work-or')].map(el => {
          const style = getComputedStyle(el);
          return [el.innerText, style.textTransform, style.letterSpacing];
        })"""
    ) == [["or", "none", "normal"]]
    expect(page.locator("[data-review-work-tables]")).to_contain_text("In bulk")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


# Each Review work half's label as drawn: innerText applies text-transform,
# so it reads the case a sighted reader sees.
KICKERS = """() => [...document.querySelectorAll('.review-work-kicker')].map(el => {
  const style = getComputedStyle(el);
  return [el.innerText, style.textTransform, style.letterSpacing];
})"""


def test_my_review_works_halves_are_labelled_in_sentence_case(page, component_origin):
    """My review work's One at a time and In bulk labels are sentence case,
    with no uppercase or extra letter-spacing (the Administrator,
    2026-12-09)."""
    page.set_viewport_size({"width": 1280, "height": 768})
    page.goto(component_origin + PATH)
    assert page.evaluate(KICKERS) == [
        ["One at a time", "none", "normal"],
        ["In bulk", "none", "normal"],
    ]


@pytest.mark.parametrize("path", [HOME_PATH, PATH, GREYED_CARD_PATH])
def test_review_work_stacks_one_at_a_time_on_a_phone(
    page, component_origin, axe_source, path
):
    """At 320px the pane is on top at full width with its button (or reason)
    after its text, then a horizontal "or" rule, then the tables; nothing
    scrolls sideways."""
    page.set_viewport_size({"width": 320, "height": 640})
    page.goto(component_origin + path)
    page.evaluate("document.fonts.ready.then(() => true)")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    parts = page.evaluate(SPLIT)
    pane, rule, tables = parts["pane"], parts["or"], parts["tables"]
    assert pane["bottom"] < rule["y"] < rule["bottom"] < tables["y"]
    assert pane["width"] == rule["width"] == tables["width"] == parts["split"]["width"]
    assert rule["height"] < 30
    assert parts["action"]["y"] >= parts["text"]["bottom"]
    assert parts["action"]["right"] <= pane["right"]
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


def test_a_greyed_pane_shows_the_menus_reason_not_a_link(
    page, component_origin, axe_source
):
    """While the menu greys the wizard out, the pane shows the menu's reason
    as muted text where the button would be (right below its text), never a
    link."""
    page.set_viewport_size({"width": 1280, "height": 768})
    page.goto(component_origin + GREYED_CARD_PATH)
    page.evaluate("document.fonts.ready.then(() => true)")
    assert_side_by_side(page.evaluate(SPLIT))
    pane = page.locator("[data-review-wizard-card]")
    expect(pane.get_by_role("link")).to_have_count(0)
    reason = pane.locator("[data-review-wizard-reason]")
    expect(reason).to_have_text(GREYED_REASON)
    assert reason.evaluate("el => getComputedStyle(el).color") == page.evaluate(
        "getComputedStyle(document.querySelector('.review-work-wizard-help')).color"
    )
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("width", [320, 1280])
def test_without_the_wizard_the_tables_take_the_full_width(
    page, component_origin, width
):
    """Without the menu's wizard entry there is no pane, no "or" and no By
    table label: the stream panels take the full width."""
    page.set_viewport_size({"width": width, "height": 768})
    page.goto(component_origin + NO_CARD_PATH)
    parts = page.evaluate(SPLIT)
    assert parts["pane"] is None and parts["or"] is None
    assert parts["tables"]["width"] == parts["split"]["width"]
    expect(page.locator("[data-review-work-tables]")).not_to_contain_text("In bulk")
    expect(page.locator("[data-review-stream]")).to_have_count(5)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


# Census changes' answer to a decision that stands, and to one it did not
# record since someone else changed the item first.
SAVED = '<!doctype html><p data-confirm-announce data-pk-outcome="saved">Accepted.</p>'
STALE_NOTICE = STALE.format(name="Deceased for Member DUID 5 in Family DUID 1234")
REFUSED = f"<!doctype html><p data-confirm-announce>{STALE_NOTICE}</p>"


def refuse_decisions(page, origin, position, redrawn):
    """Answer a POST to Census changes as not recorded, and the address of
    the run's page ``position``, which redraws it, with ``redrawn``."""
    page.route(
        "**/admin/reports/census/",
        lambda route: route.fulfill(content_type="text/html", body=REFUSED),
    )
    page.route(
        "**" + page_url(RUN, position),
        lambda route: route.fulfill(response=route.fetch(url=origin + redrawn)),
    )


@pytest.mark.parametrize("width", [320, 1366])
def test_a_decision_not_recorded_is_said_above_the_section(
    page, component_origin, width
):
    """A Member page says it above its rows, in view and clear of the button
    that takes focus, and moves none of them (#3756, UI-R-011)."""
    errors = watch(page)
    page.set_viewport_size({"width": width, "height": 600})
    page.goto(component_origin + PAGE_PATHS[1])
    refuse_decisions(page, component_origin, 2, MEMBER_ACCEPTED_PATH)
    section = page.locator("#review-section")
    line = page.locator("#review-member-decision-notice")
    row = section.locator(f"#review-member-census-row-{DECEASED}")

    def place():
        """The row's top in its section, whatever the scroll."""
        return row.bounding_box()["y"] - section.bounding_box()["y"]

    has_text(line, "")
    before = place()
    accept = row.locator("[data-row-action='accept']")
    accept.click()
    dialog = page.locator("#review-member-census-decide-dialog")
    dialog.get_by_role("button", name="Record").click()
    hidden(dialog)
    has_text(line, STALE_NOTICE)
    expect(line).to_be_in_viewport()
    focused(accept)
    has_text(page.locator("main > div[role=status].visually-hidden"), STALE_NOTICE)
    assert place() == pytest.approx(before, abs=1)
    shown = line.bounding_box()
    assert accept.bounding_box()["y"] >= shown["y"] + shown["height"] - 0.5
    assert_clean(page, errors)


def test_a_decision_not_recorded_is_said_though_its_rows_are_gone(
    page, component_origin
):
    """What the other person did left the page nothing to list, so the redrawn
    section has no line of its own: the words still show, first in it."""
    errors = watch(page)
    page.set_viewport_size({"width": 1366, "height": 700})
    page.goto(component_origin + PAGE_PATHS[0])
    refuse_decisions(page, component_origin, 1, NOT_LISTED_PATH)
    section = page.locator("#review-section")
    section.locator("[data-row-action='accept']").first.click()
    dialog = page.locator("#review-family-census-decide-dialog")
    dialog.get_by_role("button", name="Record").click()
    visible(section.locator("[data-review-unlisted]"))
    line = section.locator(":scope > :first-child")
    has_text(line, STALE_NOTICE)
    visible(line.locator(".icon"))
    visible(line)
    assert_clean(page, errors)


def test_accept_on_a_family_page_redraws_its_section_in_place(page, component_origin):
    """The Family page's section is the hub's: Accept opens Census changes'
    own dialog and posts there, the section is redrawn in place from the
    page's own address with Accept pressed and focused, and neither
    navigation row moves; nothing reloads. Its decisions are labelled, as
    on the stream's worklist (#2768), and Accept keeps its word and size."""
    errors = watch(page)
    page.set_viewport_size({"width": 1024, "height": 700})
    page.goto(component_origin + PAGE_PATHS[0])
    page.evaluate(MARK)
    sent = []

    def census(route):
        """Keep the decision's body; answer as Census changes does."""
        if route.request.method != "POST":
            route.continue_()
            return
        sent.append(route.request.post_data)
        route.fulfill(content_type="text/html", body=SAVED)

    def here(route):
        """The page's own address after the decision: the accepted page."""
        route.fulfill(response=route.fetch(url=component_origin + ACCEPTED_PATH))

    page.route("**/admin/reports/census/", census)
    page.route("**" + page_url(RUN, 1), here)
    section = page.locator("#review-section")
    expect(section.get_by_text("1 more in this stream for this Family")).to_be_visible()
    before = page.evaluate(SLOTS)
    row = section.get_by_role("table", name="Changed fields").get_by_role(
        "row", name="Home address"
    )
    accept = row.get_by_role(
        "button", name="Accept Home address for Sample (Family DUID 7001)"
    )
    has_attribute(accept, "aria-pressed", "false")
    words = row.locator(".decision-buttons .decision-word").all_inner_texts()
    assert words[:3] == ["Accept", "Edit", "Ignore"], words
    box = accept.bounding_box()
    accept.click()
    dialog = page.locator("#review-family-census-decide-dialog")
    visible(dialog)
    has_text(dialog.locator("h2"), "Accept Home address for Sample (Family DUID 7001)?")
    dialog.get_by_role("button", name="Record").click()
    hidden(dialog)
    row = section.get_by_role("table", name="Changed fields").get_by_role(
        "row", name="Home address"
    )
    has_text(row.locator(".stage-chip .status-word"), "To enter by hand")
    accept = row.locator("[data-row-action='accept']")
    has_attribute(accept, "aria-pressed", "true")
    focused(accept)
    has_text(accept.locator(".decision-word"), "Accept")
    after = accept.bounding_box()
    assert (after["width"], after["height"]) == (box["width"], box["height"])
    assert "decide=accept" in sent[-1]
    assert page.evaluate(MARKED) == "kept"
    assert page.url.endswith(PAGE_PATHS[0])
    assert page.evaluate(SLOTS) == before
    assert_clean(page, errors)


@pytest.mark.parametrize("width", [320, 1366])
def test_accept_on_a_member_page_keeps_both_rows_in_place(
    page, component_origin, width
):
    """A Member page's section is the hub Member tab's: Accept opens Census
    changes' own dialog and posts there, the section is redrawn in place
    from the page's own address with Accept pressed and focused, and
    neither navigation row moves nor the page scrolls, on a page taller
    than the screen, scrolled to the change."""
    errors = watch(page)
    page.set_viewport_size({"width": width, "height": 600})
    page.goto(component_origin + PAGE_PATHS[1])
    assert page.evaluate("document.documentElement.scrollHeight > innerHeight")
    page.evaluate(MARK)
    sent = []

    def census(route):
        """Keep the decision's body; answer as Census changes does."""
        if route.request.method != "POST":
            route.continue_()
            return
        sent.append(route.request.post_data)
        route.fulfill(content_type="text/html", body=SAVED)

    def here(route):
        """The page's own address after the decision: the accepted page."""
        route.fulfill(response=route.fetch(url=component_origin + MEMBER_ACCEPTED_PATH))

    page.route("**/admin/reports/census/", census)
    page.route("**" + page_url(RUN, 2), here)
    section = page.locator("#review-section")
    row = section.locator(f"#review-member-census-row-{DECEASED}")
    # Centred, so it is clear of the pinned bottom row and the click below
    # scrolls nothing.
    row.evaluate("node => node.scrollIntoView({block: 'center'})")
    scrolled = page.evaluate("scrollY")
    before = page.evaluate(SLOTS)
    accept = row.locator("[data-row-action='accept']")
    has_attribute(accept, "aria-pressed", "false")
    accept.click()
    dialog = page.locator("#review-member-census-decide-dialog")
    visible(dialog)
    dialog.get_by_role("button", name="Record").click()
    hidden(dialog)
    accept = section.locator(
        f"#review-member-census-row-{DECEASED} [data-row-action='accept']"
    )
    has_attribute(accept, "aria-pressed", "true")
    focused(accept)
    assert "decide=accept" in sent[-1]
    assert page.evaluate(MARKED) == "kept"
    assert page.url.endswith(PAGE_PATHS[1])
    assert page.evaluate("scrollY") == scrolled
    assert page.evaluate(SLOTS) == before
    assert_clean(page, errors)


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    ("path", "row", "name"),
    [(FOCUS_PATH, "bottom", "Next"), (BACK_PATH, "top", "Previous")],
)
def test_a_move_puts_focus_on_the_control_used(
    page, component_origin, path, row, name, width
):
    """The page Next or Previous opens puts focus on that control, in the
    row it was used in, so Enter moves on again; the page opens at its top,
    with the control on screen and both rows where an unfocused page has
    them (an autofocus would scroll a phone's page to the bottom)."""
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(component_origin + PAGE_PATHS[1])
    unfocused = page.evaluate(SLOTS)
    page.goto(component_origin + path)
    control = page.locator(f'[data-review-nav="{row}"]').get_by_role(
        "button", name=name
    )
    focused(control)
    assert page.evaluate("scrollY") == 0
    box = control.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 700
    assert page.evaluate(SLOTS) == unfocused


# Each navigation button's row, move and box, and its row's actions' box.
NAV_BUTTONS = """() => [...document.querySelectorAll(
    '[data-review-nav] [data-review-move]')].map((button) => {
  const row = button.closest('[data-review-nav]');
  const {left, right, top, bottom} = button.getBoundingClientRect();
  const bar = row.querySelector('.review-wizard-actions').getBoundingClientRect();
  return {row: row.dataset.reviewNav, move: button.dataset.reviewMove,
    left, right, top, bottom, barLeft: bar.left, barRight: bar.right};
})"""


def overlap(one, other):
    """Whether the boxes ``one`` and ``other`` share any area."""
    across = min(one["right"], other["right"]) - max(one["left"], other["left"])
    down = min(one["bottom"], other["bottom"]) - max(one["top"], other["top"])
    return across > 0.5 and down > 0.5


def assert_row_fits(where, boxes, screen):
    """The navigation row's buttons ``boxes`` (NAV_BUTTONS's) never overlap;
    each lies inside its row and the ``screen``'s width and is a 44 px tap
    target; Previous starts at the row's left, Next ends at its right and
    Finish is centred, on whichever lines the row draws them."""
    assert [box["move"] for box in boxes].count("finish") == 1, (where, boxes)
    for i, box in enumerate(boxes):
        what = (where, box)
        assert box["left"] >= max(0, box["barLeft"]) - 0.5, what
        assert box["right"] <= min(screen, box["barRight"]) + 0.5, what
        assert box["right"] - box["left"] >= 44, what
        assert box["bottom"] - box["top"] >= 44, what
        assert not any(overlap(box, other) for other in boxes[i + 1 :]), what
        if box["move"] == "previous":
            assert abs(box["left"] - box["barLeft"]) <= 1, what
        elif box["move"] == "next":
            assert abs(box["right"] - box["barRight"]) <= 1, what
        else:
            gap = (box["left"] - box["barLeft"]) - (box["barRight"] - box["right"])
            assert abs(gap) <= 2, what


@pytest.mark.parametrize("scale", ["125%", "150%", "200%"])
@pytest.mark.parametrize("width", [320, 390])
def test_larger_text_wraps_the_rows_onto_a_phone(page, component_origin, width, scale):
    """With larger text on a 320 or 390 px phone, both navigation rows
    reflow rather than run past the screen's edge (WCAG 1.4.4, 1.4.10;
    #3433): the page never scrolls sideways, and in each row Previous,
    Finish and Next never overlap, each lies wholly inside the row and the
    screen, is a 44 px tap target and takes a tap (nothing covers it once
    scrolled to), on every run page."""
    larger_text(page, scale)
    page.set_viewport_size({"width": width, "height": 700})
    for path in PAGE_PATHS:
        page.goto(component_origin + path)
        where = f"{path} at {width} px, {scale} text"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
            f"the page scrolls sideways: {where}"
        )
        screen = page.evaluate("document.documentElement.clientWidth")
        buttons = page.evaluate(NAV_BUTTONS)
        for row in ("top", "bottom"):
            assert_row_fits(
                (where, row), [box for box in buttons if box["row"] == row], screen
            )
            moves = page.locator(f'[data-review-nav="{row}"] [data-review-move]')
            for i in range(moves.count()):
                # Playwright's own checks: visible, stable, enabled and the
                # one element a tap at its centre reaches.
                moves.nth(i).click(trial=True, timeout=5000)


# Each decision on the New Member's addition line: its word, whether it is
# available, its box and the line's.
ADDITION_BUTTONS = """() => [...document.querySelectorAll(
    '.census-addition button')].map((button) => {
  const {left, right, top, bottom} = button.getBoundingClientRect();
  const line = button.closest('.census-addition').getBoundingClientRect();
  return {name: button.getAttribute('aria-label'),
    available: button.getAttribute('aria-disabled') !== 'true',
    left, right, top, bottom, lineLeft: line.left, lineRight: line.right};
})"""


@pytest.mark.parametrize("scale", ["150%", "200%"])
@pytest.mark.parametrize("width", [320, 390])
@pytest.mark.parametrize("path", [PAGE_PATHS[2], HUB_NEW_MEMBER])
def test_larger_text_wraps_a_new_members_decisions_onto_a_phone(
    page, component_origin, path, width, scale
):
    """With larger text on a 320 or 390 px phone, a New Member's "Adding
    this Member:" decisions wrap by the line's own width rather than run
    past the screen's edge (WCAG 1.4.4, 1.4.10; #3435), on the review
    wizard's New Member page and the Family hub's Member tab, which draw
    the line alike: the page never scrolls sideways, and each decision
    lies wholly inside the line and the screen, overlaps no other and, if
    available (Accept and Ignore), takes a tap."""
    larger_text(page, scale)
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(component_origin + path)
    where = f"{path} at {width} px, {scale} text"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
        f"the page scrolls sideways: {where}"
    )
    screen = page.evaluate("document.documentElement.clientWidth")
    boxes = page.evaluate(ADDITION_BUTTONS)
    assert len(boxes) == 3, (where, boxes)
    for i, box in enumerate(boxes):
        what = (where, box)
        assert box["left"] >= max(0, box["lineLeft"]) - 0.5, what
        assert box["right"] <= min(screen, box["lineRight"]) + 0.5, what
        assert not any(overlap(box, other) for other in boxes[i + 1 :]), what
    if path == PAGE_PATHS[2] and boxes[1]["top"] > boxes[0]["bottom"]:
        # Stacked in one column, every decision is as wide as the widest
        # (a grid column, not a flex wrap that leaves each its own width).
        for edge in ("left", "right"):
            assert max(b[edge] for b in boxes) - min(b[edge] for b in boxes) <= 0.5, (
                f"the stacked decisions differ in width: {where}",
                boxes,
            )
    assert [box["name"].split()[0] for box in boxes if box["available"]] == [
        "Accept",
        "Ignore",
    ], (where, boxes)
    available = page.locator(".census-addition button:not([aria-disabled=true])")
    for i in range(available.count()):
        # Playwright's own checks: visible, stable, enabled and the one
        # element a tap at its centre reaches, once scrolled to.
        available.nth(i).click(trial=True, timeout=5000)


# The Accept-and-Ignore pair's width, from Accept's left edge to Ignore's
# right edge, and the line's font size, both in px.
PAIR_WIDTH = """() => {
  const line = document.querySelector('.census-addition');
  const [accept, ignore] = [...line.querySelectorAll(
      'button:not([aria-disabled=true])')].map((b) => b.getBoundingClientRect());
  return {pair: ignore.right - accept.left,
    font: parseFloat(getComputedStyle(line).fontSize)};
}"""


def test_a_new_members_decision_pair_fits_under_the_wrap_step(page, component_origin):
    """At default text on a wide window, the New Member line's Accept and
    Ignore pair measures under 12.8em of the line's text, so the 13em step
    below which they stack (stewardship-review.css, #3435) keeps headroom:
    a longer decision word or a wider font that pushed the pair past 13em
    would overflow in a band of sizes the four phone cases might miss."""
    page.set_viewport_size({"width": 1366, "height": 800})
    page.goto(component_origin + PAGE_PATHS[2])
    measured = page.evaluate(PAIR_WIDTH)
    em = measured["pair"] / measured["font"]
    print(f"decision pair: {em:.3f}em")
    assert em < 12.8, f"the Accept/Ignore pair is {em:.2f}em wide, near the 13em step"


PLEDGES = "**/admin/reports/financial/pledges/"


def pledge_answers(page, origin, redrawn):
    """Answer a POST to Pledges as its page does (a notice), and the page's
    own address, which the section redraws from, with ``redrawn``. Returns
    the POST bodies sent."""
    sent = []

    def pledges(route):
        """Keep the decision's body; answer as Pledges does, with a notice."""
        sent.append(route.request.post_data)
        route.fulfill(
            content_type="text/html",
            body=SAVED.replace("Accepted.", "Pledge recorded."),
        )

    page.route(PLEDGES, pledges)
    page.route(
        "**" + page_url(RUN, 1),
        lambda route: route.fulfill(response=route.fetch(url=origin + redrawn)),
    )
    return sent


def pledge_editor(page):
    """Open the pledge's Edit and return its dialog."""
    section = page.locator("#review-section")
    section.get_by_role("table", name="The Family's pledge").locator(
        "[data-row-action='edit']"
    ).click()
    editor = page.locator("dialog[open]")
    visible(editor)
    return editor


@pytest.mark.parametrize("redrawn", [PLEDGE_EDITED_PATH, PLEDGE_PATH])
def test_a_saved_pledge_edit_says_nothing_was_lost(page, component_origin, redrawn):
    """A Pledges page's Edit: Save posts what was typed and the section
    redraws in place: no "Changes you typed ... were not kept" line, since
    what was typed was saved (#2123, R52 Part W). Redrawn edited, the pledge
    has no Edit form any more (regression cover); redrawn still To review
    (a read that does not show the edit yet), its Edit form is drawn anew,
    the case the line was wrongly shown for."""
    errors = watch(page)
    page.goto(component_origin + PLEDGE_PATH)
    page.evaluate(MARK)
    sent = pledge_answers(page, component_origin, redrawn)
    editor = pledge_editor(page)
    editor.get_by_label("Annual pledge in dollars").fill("1,300")
    editor.get_by_label("Frequency").select_option("monthly")
    editor.get_by_role("button", name="Save").click()
    hidden(editor)
    has_text(
        page.locator("main > div[role=status].visually-hidden"), "Pledge recorded."
    )
    assert "decide=edit" in sent[-1] and "value_amount=1%2C300" in sent[-1]
    assert page.evaluate(MARKED) == "kept"
    assert page.locator("[data-edits-lost]").count() == 0
    assert_clean(page, errors)


def test_unsaved_edit_typing_is_still_noted_when_redrawn(page, component_origin):
    """What was typed into Edit and not saved is still noted as lost when
    another decision redraws the section and draws the editor anew: only
    the applied dialog's own form forgets its typing."""
    page.goto(component_origin + PLEDGE_PATH)
    sent = pledge_answers(page, component_origin, PLEDGE_PATH)
    editor = pledge_editor(page)
    editor.get_by_label("Annual pledge in dollars").fill("1,300")
    editor.get_by_role("button", name="Cancel").click()
    hidden(editor)
    page.locator("#review-section").get_by_role(
        "table", name="The Family's pledge"
    ).locator("[data-row-action='accept']").click()
    dialog = page.locator("dialog[open]")
    visible(dialog)
    dialog.get_by_role("button", name="Record").click()
    hidden(dialog)
    assert "decide=accept" in sent[-1]
    visible(page.locator("[data-edits-lost]"))


# The focused element: its name (its label, or the start of its words),
# whether it is a control (not a focusable scroll region), a row's decision
# or in the bottom row, its top and bottom, the pinned bottom row's top, and
# the bottom of the shell's sticky top bar (0 where it is not drawn).
FOCUSED = """() => {
  const control = document.activeElement;
  const box = control.getBoundingClientRect();
  const bar = document.querySelector('.topbar');
  const sticky = bar && getComputedStyle(bar).position === 'sticky';
  const labelledBy = (control.getAttribute('aria-labelledby') || '').split(' ')
    .map((id) => document.getElementById(id)).filter(Boolean)
    .map((label) => label.textContent.trim()).join(' ');
  return {
    name: control.getAttribute('aria-label') || labelledBy
      || control.textContent.trim().replace(/\\s+/g, ' ').slice(0, 60),
    control: control.matches(
      'a, button, input, select, textarea, summary, [data-clip-tip]'),
    decision: control.hasAttribute('data-row-action'),
    bottomRow: Boolean(control.closest('[data-review-nav="bottom"]')),
    top: box.top,
    bottom: box.bottom,
    rowTop: document.querySelector('[data-review-nav="bottom"]')
      .getBoundingClientRect().top,
    barBottom: sticky ? bar.getBoundingClientRect().bottom : 0,
  };
}"""


@pytest.mark.parametrize(
    "size",
    [
        (320, 600, "100%"),
        (390, 700, "100%"),
        (1366, 600, "100%"),
        (320, 600, "200%"),
        (390, 700, "150%"),
    ],
)
@pytest.mark.parametrize("path", PAGE_PATHS)
def test_tab_never_leaves_focus_under_the_bottom_row(
    page, component_origin, path, size
):
    """Tab from the top row through each page's section to the bottom row
    stops every control it focuses clear of the bottom row pinned over the
    screen's foot, and of the phone's sticky top bar: keyboard focus is
    never hidden under the page's own controls (WCAG 2.2 2.4.11, UI-A-001;
    #2354). So too with larger text on a phone, where the rows wrap onto
    two or three lines (#3433) and the page's bottom scroll padding
    follows the pinned row's height. A focusable scroll region (a wide
    table's) need only show enough to see it has focus: Firefox leaves one
    that is partly on screen where it is, and one taller than the room
    cannot be whole."""
    width, height, scale = size
    larger_text(page, scale)
    page.set_viewport_size({"width": width, "height": height})
    page.goto(component_origin + path)
    page.locator('[data-review-nav="top"] button').last.focus()
    decisions = 0
    for _ in range(100):
        page.keyboard.press("Tab")
        # WebKit scrolls to the control in a later task than the one that
        # focuses it, so the place read at once can be the unscrolled one
        # (#3859).
        painted(page)
        focused = page.evaluate(FOCUSED)
        if focused["bottomRow"]:
            break
        decisions += focused["decision"]
        where = f"{focused['name']!r} at {width}x{height}, {scale} text"
        if not focused["control"]:
            shown = min(focused["bottom"], focused["rowTop"]) - max(
                focused["top"], focused["barBottom"]
            )
            assert shown >= 24, (f"{where} is hidden", focused)
            continue
        assert focused["bottom"] <= focused["rowTop"] + 0.5, (
            f"{where} is under the bottom row",
            focused,
        )
        assert focused["top"] >= focused["barBottom"] - 0.5, (
            f"{where} is under the top bar",
            focused,
        )
    else:
        pytest.fail("Tab never reached the bottom row")
    assert decisions, "Tab focused no decision"


# A little more than a review region's 60-second pace, and than its 5-second
# wait to look again.
MINUTE, AGAIN = 61 * 1000, 6 * 1000


def left_open(page, origin, path, decided, *, width=1366, height=700):
    """Open the page at ``path`` under a fake clock, the pointer off its
    section, and answer its checks with ``decided`` (the page after a
    colleague's decision); returns the checks' addresses."""
    page.set_viewport_size({"width": width, "height": height})
    page.clock.install(time=NOW)
    # The header's Background work poll, which the clock brings on and the
    # component server does not answer: the counts the page already shows.
    work = {"queued": 0, "running": 1, "retry_wait": 0, "abandoned": 0, "active": 1}
    counts = {"counts": work, "delivery_unknown": 0, "delivery_unknown_other": 0}
    page.route("**/admin/background/counts", lambda route: route.fulfill(json=counts))
    page.goto(origin + path)
    page.mouse.move(1, 1)
    page.evaluate(MARK)
    checks = []

    def answer(route):
        """Serve the decided page to a check."""
        checks.append(route.request.url)
        route.fulfill(response=route.fetch(url=origin + decided))

    page.route(lambda url: "live=" in url, answer)
    return checks


@pytest.mark.parametrize(
    ("position", "decided", "item"),
    [
        (1, ACCEPTED_PATH, "review-family-census-row-"),
        (2, MEMBER_ACCEPTED_PATH, "review-member-census-row-"),
        (3, NEW_MEMBER_ACCEPTED_PATH, "review-member-census-row-"),
    ],
)
def test_a_colleagues_decision_appears_on_an_open_page(
    page, component_origin, position, decided, item
):
    """A minute on, the item a colleague accepted shows its new stage, its
    pressed Accept and its tag, in place: focus and both navigation rows stay
    where they were and nothing reloads (#3803)."""
    errors = watch(page)
    checks = left_open(page, component_origin, PAGE_PATHS[position - 1], decided)
    row = page.locator(f"#review-section [id^='{item}']").first
    has_attribute(row.locator("[data-row-action='accept']"), "aria-pressed", "false")
    # Without scrolling: on a page scrolled to its end the browser keeps what
    # shows in place, which moves the row that is out of sight.
    page.locator('[data-review-nav="bottom"] [data-review-move="finish"]').evaluate(
        "(button) => button.focus({preventScroll: true})"
    )
    before = page.evaluate(SLOTS)
    page.clock.fast_forward(MINUTE)
    visible(row.locator("[data-live-tag]"))
    has_attribute(row.locator("[data-row-action='accept']"), "aria-pressed", "true")
    expect(page.locator("[data-live-tag]:visible")).to_have_count(1)
    focused(page.locator('[data-review-nav="bottom"] [data-review-move="finish"]'))
    assert len(checks) == 1
    assert page.evaluate(SLOTS) == before
    assert page.evaluate(MARKED) == "kept"
    assert_clean(page, errors)


def test_stale_buttons_go_when_a_colleague_settled_the_item(page, component_origin):
    """An item that offers nothing more loses its buttons and the section its
    Actions column and dialogs, with the tag shown (#3803)."""
    left_open(page, component_origin, PAGE_PATHS[0], SETTLED_PATH)
    section = page.locator("#review-section")
    expect(section.locator("[data-row-action='accept']")).to_have_count(1)
    page.clock.fast_forward(MINUTE)
    visible(section.locator("[data-live-tag]"))
    expect(section.locator("[data-row-action]")).to_have_count(0)
    expect(section.locator("dialog")).to_have_count(0)
    assert page.evaluate(MARKED) == "kept"


def test_an_open_dialog_and_its_note_hold_the_check(page, component_origin):
    """While a decision's dialog is open nothing is checked or redrawn, so
    the note being typed and its focus stay; the check follows once the
    dialog is closed and focus has left the section (#3803)."""
    checks = left_open(page, component_origin, PAGE_PATHS[0], ACCEPTED_PATH)
    section = page.locator("#review-section")
    section.locator("[data-row-action='accept']").click()
    dialog = page.locator("#review-family-census-decide-dialog")
    note = dialog.get_by_label("Note (optional)")
    note.fill("Called the Family")
    page.mouse.move(1, 1)
    page.clock.fast_forward(2 * MINUTE)
    page.evaluate("() => true")  # One round trip after the clock jump.
    assert checks == []
    visible(dialog)
    focused(note)
    assert note.input_value() == "Called the Family"
    # A note left in the closed dialog would still hold the check, as any
    # unapplied change does, until the dialog opens again and empties it.
    note.fill("")
    page.keyboard.press("Escape")
    hidden(dialog)
    focused(section.locator("[data-row-action='accept']"))  # Given back first.
    # The dialog's backdrop, a part of the section, was under the pointer
    # until it moves; what the page still does on closing runs first.
    page.mouse.move(2, 2)
    page.clock.fast_forward(1000)
    page.evaluate("document.activeElement.blur()")
    page.clock.fast_forward(AGAIN)
    visible(section.locator("[data-live-tag]"))


# The wizard page's top, from the screen's.
PAGE_TOP = "document.querySelector('[data-live-hold]').getBoundingClientRect().top"


@pytest.mark.parametrize("where", ["bottom", "top"])
def test_neither_row_moves_under_the_pointer(page, component_origin, where):
    """Once the page is scrolled past its top, a section that changes height
    can move the pinned bottom row, and the top one with the scroll, so the
    check waits while the pointer is on either row's Next. At the page's top
    neither can move, and it doesn't wait (#3803)."""
    checks = left_open(page, component_origin, PAGE_PATHS[1], MEMBER_ACCEPTED_PATH)
    # Taller than the screen whatever the fonts: a shorter page never scrolls
    # past its top, so it would hold nothing.
    page.evaluate(
        "document.querySelector('.review-wizard-body').style.paddingBottom = '800px'"
    )
    following = page.locator(f'[data-review-nav="{where}"] [data-review-move="next"]')

    def point():
        """Put the pointer on Next, with no scroll (as hover() may), and
        return Next's box."""
        box = following.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        assert following.evaluate("node => node.matches(':hover')")
        return box

    if where == "bottom":
        page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    else:
        page.evaluate(f"scrollBy(0, {PAGE_TOP} + 2)")
    assert page.evaluate(PAGE_TOP) < 0
    box = point()
    page.clock.fast_forward(MINUTE)
    page.wait_for_timeout(300)
    assert checks == []
    assert following.bounding_box() == box
    page.evaluate("scrollTo(0, 0)")
    assert page.evaluate(PAGE_TOP) >= 0
    box = point()
    page.clock.fast_forward(AGAIN)
    visible(page.locator("#review-section [data-live-tag]:not([hidden])"))
    assert following.bounding_box() == box


# The section's own blocks in order (Contact details, then the requests), and
# every id drawn twice.
BLOCKS = """() => [...document.querySelectorAll(
  "#review-section > .review-contact, #review-section > .table-scroll")]
  .map((node) => node.className)"""
TWICE = """() => [...document.querySelectorAll("[id]")].map((node) => node.id)
  .filter((id, index, ids) => ids.indexOf(id) !== index)"""


@pytest.mark.parametrize(
    ("drawn", "decided"),
    [
        (MINISTRY_PATH, MINISTRY_REPLACED_PATH),
        (MINISTRY_ALONE_PATH, MINISTRY_JOINED_PATH),
    ],
)
def test_contact_details_stay_one_block_when_the_first_request_changes(
    page, component_origin, drawn, decided
):
    """A colleague accepted the Leave, and the answer lists another request
    first than the open page does: the Join was replaced, or a request the
    page never listed now comes before the Leave. The Member's Contact
    details stay one block above the requests, neither doubled nor gone."""
    left_open(page, component_origin, drawn, decided)
    before = page.evaluate(BLOCKS)
    assert before == ["review-contact", "table-scroll"]
    page.clock.fast_forward(MINUTE)
    visible(page.locator("#review-section [data-live-tag]:not([hidden])"))
    assert page.evaluate(BLOCKS) == before
    assert page.evaluate(TWICE) == []


@pytest.mark.parametrize(
    ("drawn", "decided"),
    [
        (NEW_MEMBER_HELD_PATH, PAGE_PATHS[2]),
        (HUB_NEW_MEMBER_HELD, HUB_NEW_MEMBER),
    ],
)
def test_a_new_members_new_buttons_bring_their_dialog(
    page, component_origin, drawn, decided
):
    """A New Member's line drawn while the campaign was held offers nothing,
    and its page has no decision dialog. Once the hold ends, a check brings
    the buttons and the dialog they open, with no tag, on the review page
    and on the Family's Timeline alike (#3803)."""
    left_open(page, component_origin, drawn, decided)
    line = page.locator(".census-addition")
    expect(line).to_have_count(1)
    expect(line.locator("[data-row-action]")).to_have_count(0)
    page.clock.fast_forward(MINUTE)
    accept = line.locator("[data-row-action='accept']")
    visible(accept)
    expect(page.locator("[data-live-tag]:visible")).to_have_count(0)
    accept.click()
    visible(page.locator("dialog[open]"))
    assert page.evaluate(MARKED) == "kept"


def test_the_readers_own_decision_shows_no_tag(page, component_origin):
    """The reader's own Accept redraws the section with no tag, and the next
    check, finding the same, adds none (#3803)."""
    checks = left_open(page, component_origin, PAGE_PATHS[0], ACCEPTED_PATH)
    page.route(
        "**/admin/reports/census/",
        lambda route: route.fulfill(content_type="text/html", body=SAVED),
    )
    page.route(
        "**" + page_url(RUN, 1),
        lambda route: route.fulfill(
            response=route.fetch(url=component_origin + ACCEPTED_PATH)
        ),
    )
    accept = page.locator("#review-section [data-row-action='accept']")
    accept.click()
    dialog = page.locator("#review-family-census-decide-dialog")
    dialog.get_by_role("button", name="Record").click()
    hidden(dialog)
    has_attribute(accept, "aria-pressed", "true")
    page.mouse.move(1, 1)
    page.evaluate("document.activeElement.blur()")
    # The redrawn section is a new region, whose minute starts when a check
    # of the page's regions first sees it.
    page.clock.fast_forward(AGAIN)
    page.clock.fast_forward(MINUTE)
    recorded(page, checks, 1)
    page.wait_for_timeout(300)  # The answer is read.
    expect(page.locator("[data-live-tag]:visible")).to_have_count(0)
