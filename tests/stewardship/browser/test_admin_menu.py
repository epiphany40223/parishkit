"""The Admin menu's greyed-out entries, groups and counts (ADM-12.02 to .04).

The page is ``menu_components.py``: an Administrator's real menu for an
archived Testing campaign (``ARCHIVED_PATH``), where Production activation
and Pause and resume mail (first in Mail and Family portal) are greyed out;
the groups' tests use a Testing draft's menu on Pages and emails (``PATH``).
The menu is the shared shell's sidebar (#2662): an unavailable entry's
reason is in view under its name (admin-portal spec, "Stable menu shape"),
and each group is a heading that names its list and collapses from a
button in it (spec, "Menu groups"; UI-R-008). The
rendered markup and its ARIA are also checked without a browser in
``test_admin_navigation.py``.
"""

import pytest
from shared_ui.shell import backgrounds, text_contrast

from .menu_components import ARCHIVED_PATH, PATH
from .waits import hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

# Pause and resume mail works on a Testing draft too (#531), so the greyed
# entry is an archived campaign's.
REASON = "The campaign is archived"


def _sidebar(page):
    """The Admin menu, with the drawer opened below 60rem."""
    toggle = page.get_by_role("button", name="Menu")
    if toggle.is_visible() and toggle.get_attribute("aria-expanded") == "false":
        toggle.click()
    visible(page.locator("#sidebar"))
    return page.get_by_role("navigation", name="Administration")


def _greyed(page):
    """Pause and resume mail, greyed out for an archived campaign, and its
    reason."""
    entry = _sidebar(page).get_by_role("link", name="Pause and resume mail")
    return entry, page.locator("#" + entry.get_attribute("aria-describedby"))


def _box(locator):
    """The element's box as (left, top, right, bottom)."""
    box = locator.bounding_box()
    return box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"]


@pytest.mark.parametrize("width", [390, 1280])
def test_greyed_entry_is_a_described_link_that_goes_nowhere(
    page, component_origin, width
):
    """No href; keyboard-reachable; its reason is its accessible description
    and is in view under its name, inside the entry (UI-R-013)."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + ARCHIVED_PATH)
    entry, reason = _greyed(page)
    assert entry.get_attribute("href") is None
    expect(entry).to_have_attribute("aria-disabled", "true")
    expect(entry).to_be_disabled()
    expect(entry).to_have_accessible_description(REASON)
    visible(reason)
    assert reason.inner_text() == REASON
    name, words, row = (
        _box(entry.locator(".nav-label")),
        _box(reason),
        _box(entry),
    )
    assert words[1] >= name[3] - 1
    assert row[0] <= words[0] and words[2] <= row[2] and words[3] <= row[3] + 1
    # Activating it does nothing: no navigation. (Playwright treats
    # aria-disabled as disabled, so its click must be forced.)
    entry.focus()
    entry.press("Enter")
    entry.click(force=True)
    assert page.url == component_origin + ARCHIVED_PATH
    # Its grey still reads clearly, and it does not look like a link.
    assert entry.evaluate("node => getComputedStyle(node).cursor") == "not-allowed"
    # The page never scrolls sideways.
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_the_reason_never_moves_anything(browser_engine, component_origin):
    """The reason is always shown, so pointing at, focusing or tapping the
    entry opens no tip and moves no entry (no layout shift)."""
    context = browser_engine.new_context(
        has_touch=True, viewport={"width": 1280, "height": 900}
    )
    try:
        page = context.new_page()
        page.goto(component_origin + ARCHIVED_PATH)
        entry, reason = _greyed(page)
        links = _sidebar(page).get_by_role("link")

        def layout():
            """Every menu entry's offset box, in menu order (scrolling aside)."""
            return links.evaluate_all(
                "links => links.map(link => [link.offsetLeft, link.offsetTop,"
                " link.offsetWidth, link.offsetHeight])"
            )

        before = layout()
        entry.hover()
        page.wait_for_timeout(400)
        entry.focus()
        page.keyboard.press("Escape")
        entry.tap(force=True)
        assert layout() == before
        visible(reason)
        assert page.locator('[role="tooltip"]:visible').count() == 0
        assert page.url == component_origin + ARCHIVED_PATH
    finally:
        context.close()


def test_each_group_is_a_heading_that_names_its_list(page, component_origin):
    """The groups are headings, in menu order; each names its list, so a
    screen reader says which group an entry is in."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + PATH)
    sidebar = _sidebar(page)
    headings = sidebar.get_by_role("heading", level=2)
    assert headings.all_inner_texts()[:2] == [
        "Campaign setup",
        "Mail and Family portal",
    ]
    mail = sidebar.get_by_role("list", name="Mail and Family portal")
    visible(mail.get_by_role("link", name="Sent mail"))
    # Report emails ends Reports and queries, and is in no other group (#4526).
    reports = sidebar.get_by_role("list", name="Reports and queries")
    visible(reports.get_by_role("link").last)
    assert reports.get_by_role("link").last.inner_text() == "Report emails"
    assert sidebar.get_by_role("link", name="Report emails").count() == 1
    visible(sidebar.locator('a[aria-current="page"]'))


@pytest.mark.parametrize("width", [390, 1280])
def test_groups_collapse_and_each_browser_remembers_them(page, component_origin, width):
    """Each group collapses from a button in its heading (UI-R-008, decision
    14 kept): every group starts open, a collapsed one stays collapsed on the
    next page, the group holding the current page always starts open (its
    remembered state kept), and opening a group again forgets it. The drawer
    below 60rem behaves the same."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    sidebar = _sidebar(page)
    # Every group starts open, its heading still a heading.
    toggles = sidebar.locator("h2 > button[data-nav-group-toggle]")
    assert toggles.count() == sidebar.get_by_role("heading", level=2).count() > 2
    for index in range(toggles.count()):
        expect(toggles.nth(index)).to_have_attribute("aria-expanded", "true")
    campaign = sidebar.get_by_role("button", name="Campaign setup")
    mail = sidebar.get_by_role("button", name="Mail and Family portal")
    # The current page, Pages and emails, is in Campaign setup.
    visible(
        sidebar.get_by_role("list", name="Campaign setup").locator(
            'a[aria-current="page"]'
        )
    )
    # Collapsing moves the button nowhere.
    top = mail.bounding_box()["y"]
    mail.click()
    expect(mail).to_have_attribute("aria-expanded", "false")
    hidden(sidebar.get_by_role("link", name="Sent mail"))
    assert abs(mail.bounding_box()["y"] - top) < 1
    campaign.click()
    expect(campaign).to_have_attribute("aria-expanded", "false")
    stored = page.evaluate(
        "JSON.parse(localStorage.getItem('pk-nav-collapsed:stewardship'))"
    )
    assert stored == {"campaign": True, "mail": True}
    # On the next page Mail and Family portal stays collapsed; Campaign
    # setup, which holds the current page, starts open and is still
    # remembered as collapsed.
    page.reload()
    sidebar = _sidebar(page)
    campaign = sidebar.get_by_role("button", name="Campaign setup")
    mail = sidebar.get_by_role("button", name="Mail and Family portal")
    expect(mail).to_have_attribute("aria-expanded", "false")
    expect(campaign).to_have_attribute("aria-expanded", "true")
    visible(sidebar.locator('a[aria-current="page"]'))
    assert page.evaluate(
        "JSON.parse(localStorage.getItem('pk-nav-collapsed:stewardship'))"
    ) == {"campaign": True, "mail": True}
    # Opening a group again forgets it; the key goes with the last one.
    mail.click()
    expect(mail).to_have_attribute("aria-expanded", "true")
    visible(sidebar.get_by_role("link", name="Sent mail"))
    campaign.click()
    campaign.click()
    assert page.evaluate("localStorage.getItem('pk-nav-collapsed:stewardship')") is None
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_open_counts_read_with_their_entry(page, component_origin):
    """A queue's count sits inside its entry and is announced with it (#585)."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + PATH)
    sidebar = _sidebar(page)
    for name, count in (
        ("Additional information", "3"),
        ("Ministry requests", "1,250"),
    ):
        link = sidebar.locator("a", has_text=name)
        # The hidden text names the stage it counts (#2331).
        expect(link).to_have_accessible_name(f"{name} (To review: {count})")
        pill = link.locator(".nav-todo")
        visible(pill)
        assert pill.inner_text() == count
        # The number stays inside its entry rather than spilling out of it.
        box, number = link.bounding_box(), pill.bounding_box()
        assert box["x"] <= number["x"]
        assert number["x"] + number["width"] <= box["x"] + box["width"]
        assert box["y"] <= number["y"]
        assert number["y"] + number["height"] <= box["y"] + box["height"]
    expect(sidebar.locator(".nav-todo")).to_have_count(2)
    # No layout shift (#585 review): the counts are rendered with the page
    # and nothing changes them while the menu is pointed at, so pointing at
    # or focusing a counted entry never moves any menu entry.
    entries = sidebar.locator(".nav-group ul a")

    def layout():
        """Every menu entry's offset box, in menu order (scrolling aside)."""
        return entries.evaluate_all(
            "links => links.map(link => [link.offsetLeft, link.offsetTop,"
            " link.offsetWidth, link.offsetHeight])"
        )

    before = layout()
    for name in ("Additional information", "Ministry requests"):
        sidebar.locator("a", has_text=name).hover()
        page.wait_for_timeout(300)
        assert layout() == before, name
        sidebar.locator("a", has_text=name).focus()
        assert layout() == before, name


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_count_shows_on_its_groups_box(page, component_origin, scheme):
    """On the box round its group (#3263) a count keeps 4.5:1 on its pill,
    at rest, pointed at and in the current entry; at rest and in the
    current entry the pill differs from what is under it."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + PATH)
    count = '#sidebar a[href="/admin/reports/ministries/"] .nav-todo'
    entry = page.locator(f"{count} >> xpath=..")
    for state in ("rest", "hover", "current"):
        if state == "hover":
            entry.hover()
        elif state == "current":
            entry.evaluate("(a) => a.setAttribute('aria-current', 'page')")
        assert text_contrast(page, count) >= 4.5, state
        pill, around = backgrounds(
            page, count, '#sidebar a[href="/admin/reports/ministries/"]'
        )
        assert state == "hover" or pill != around, state


def test_an_in_page_link_is_greyed_out_as_its_menu_entry_is(page, component_origin):
    """A page's own link to a page the menu greys out is the same greyed
    control, in the line of text, with the menu's reason (#1242); showing the
    tip moves nothing in the line."""
    from playwright.sync_api import expect

    from .menu_components import LINKS_PATH

    page.set_viewport_size({"width": 390, "height": 800})
    page.goto(component_origin + LINKS_PATH)
    line = page.locator("#report-links")
    directory = line.get_by_role("link", name="Campaign Family directory")
    assert directory.get_attribute("href") is None
    expect(directory).to_have_attribute("aria-disabled", "true")
    expect(directory).to_have_accessible_description(
        "ParishSoft data has not been downloaded yet"
    )
    # Limitations is available here, so it stays an ordinary link.
    limitations = line.get_by_role("link", name="Limitations")
    assert limitations.get_attribute("href") == "/admin/reports/limitations/"
    tip = page.locator("#" + directory.get_attribute("aria-describedby"))
    hidden(tip)
    before = [_box(limitations), _box(directory), line.bounding_box()["height"]]
    directory.focus()
    visible(tip)
    assert [_box(limitations), _box(directory), line.bounding_box()["height"]] == (
        before
    )
    page.keyboard.press("Escape")
    hidden(tip)
