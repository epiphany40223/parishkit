"""The Family hub's census tabs in the browser (#1678 slice 2).

The fixtures (``timeline_components``) serve the hub of a campaign with
census, from the census unit test's response: a Family tab and seven Member
tabs (a renamed Member with a Reviewer's value, a moved one, a deceased one,
one ParishSoft no longer lists, an unchanged one and two the Family added),
each also at its own ``?tab=`` address. These tests check that a census tab
loads its panel in place on its first choice, the stage chips and marks,
the Show unchanged disclosure (closed, moving nothing above it when opened),
a direct load of a Member tab, and that each panel is accessible and fits a
phone. The tab component's own behaviour is tested in test_tabs.py.
"""

import pytest

from .test_charts import assert_clean, watch
from .timeline_components import ADMIN, HUB_JOINED, HUB_TESTING, TAB
from .waits import focused, has_attribute, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

AXE = """async () => (await axe.run(document, {
  runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']}
})).violations.map(({id, impact, nodes}) => ({
  id, impact, html: nodes.map(node => node.html.slice(0, 300))
}))"""
# A mark outside every region, which only a full page load could lose.
MARK = "document.querySelector('h1').dataset.mark = 'kept'"
MARKED = "document.querySelector('h1').dataset.mark"
# A hub panel's layout: its content region's shown children (dialogs and
# other hidden parts have no boxes) stack without overlapping, inside the
# region, and the site footer starts at least FOOTER_GAP px below the last
# of them. The link sentence that used to end each panel is gone (#3180);
# this checks that nothing leaned on it for its spacing. The gap measures
# 49 px under a last paragraph and 61 px under a last table or Show
# unchanged (their own margin added); half the smaller still fails a panel
# whose bottom room is lost, without failing on an engine's rounding.
FOOTER_GAP = 24
LAYOUT = """(panel, footerGap) => {
  const region = panel.querySelector('[data-in-place-region]');
  const box = region.getBoundingClientRect();
  const shown = [...region.children].filter((node) => node.getClientRects().length)
    .map((node) => node.getBoundingClientRect());
  const problems = [];
  shown.forEach((part, i) => {
    if (i && part.top < shown[i - 1].bottom - 0.5) problems.push(`overlap ${i}`);
    if (part.left < box.left - 0.5 || part.right > box.right + 0.5) {
      problems.push(`outside ${i}`);
    }
  });
  const last = shown.at(-1);
  if (!last || last.bottom > box.bottom + 0.5) problems.push('region bottom');
  const footer = document.querySelector('.site-footer').getBoundingClientRect();
  if (last && footer.top - last.bottom < footerGap) {
    problems.push(`footer gap ${footer.top - last.bottom}`);
  }
  return problems;
}"""


def tab(page, name):
    """The hub's tab named ``name``."""
    return page.get_by_role("tablist", name="Family information").get_by_role(
        "tab", name=name, exact=True
    )


def test_the_family_tab_loads_in_place_with_its_stage(page, component_origin):
    """First choice fetches the Family panel alone; no reload, no jump."""
    errors = watch(page)
    page.goto(component_origin + ADMIN)
    page.evaluate(MARK)
    family = tab(page, "Family")
    has_attribute(family, "aria-selected", "false")
    family.click()
    has_attribute(family, "aria-selected", "true")
    panel = page.get_by_role("tabpanel", name="Family")
    visible(panel.get_by_role("heading", name="Family (DUID 1234)", exact=True))
    table = panel.get_by_role("table", name="Changed fields", exact=True)
    visible(table)
    row = table.get_by_role("row", name="Home address")
    assert "1 Old Road" in row.inner_text() and "9 Census Way" in row.inner_text()
    visible(row.locator(".stage-chip", has_text="To review"))
    # Unchanged fields wait, closed, behind Show unchanged.
    summary = panel.get_by_text("Show unchanged (1 field)")
    visible(summary)
    assert panel.locator("details.hub-unchanged").evaluate("node => !node.open")
    assert page.evaluate(MARKED) == "kept"
    assert page.url == component_origin + TAB["family"]
    focused(family)
    assert_clean(page, errors)


def test_show_unchanged_opens_below_without_moving_its_toggle(page, component_origin):
    """Opening the disclosure moves nothing above or at its toggle."""
    page.goto(component_origin + TAB["family"])
    panel = page.get_by_role("tabpanel", name="Family")
    summary = panel.locator("details.hub-unchanged > summary")
    before = summary.bounding_box()
    changed = panel.get_by_role(
        "table", name="Changed fields", exact=True
    ).bounding_box()
    summary.click()
    unchanged = panel.get_by_role("table", name="Unchanged fields")
    visible(unchanged)
    assert unchanged.get_by_role("row", name="Opt out of regular parish emails").count()
    assert summary.bounding_box()["y"] == pytest.approx(before["y"], abs=0.5)
    assert panel.get_by_role("table", name="Changed fields", exact=True).bounding_box()[
        "y"
    ] == pytest.approx(changed["y"], abs=0.5)


def test_member_tabs_are_named_and_show_marks_and_values(page, component_origin):
    """Member tabs carry names; marks, Reviewer's value and added Members."""
    errors = watch(page)
    page.goto(component_origin + ADMIN)
    for name in ("Adams, Requested", "Adams, Dee", "Adams, Gus", "Adams, Zed"):
        visible(tab(page, name))
    tab(page, "Adams, Requested").click()
    panel = page.get_by_role("tabpanel", name="Adams, Requested")
    # The tab is the name alone; the panel heading adds the Member's DUID.
    visible(panel.get_by_role("heading", name="Adams, Requested (DUID 3)", exact=True))
    table = panel.get_by_role("table", name="Changed fields", exact=True)
    visible(table.get_by_role("columnheader", name="Reviewer's value"))
    row = table.get_by_role("row", name="First name")
    assert "Anne" in row.inner_text() and "Ready to update" in row.inner_text()
    tab(page, "Adams, Dee").click()
    moved = page.get_by_role("tabpanel", name="Adams, Dee")
    visible(moved.locator(".status-badge", has_text="No longer in this household"))
    entered = moved.get_by_role("row", name="No longer in this household")
    visible(entered.locator(".stage-chip", has_text="Entered by hand"))
    assert moved.get_by_text("Show unchanged").count() == 0
    tab(page, "Adams, Zed").click()
    added = page.get_by_role("tabpanel", name="Adams, Zed")
    visible(added.get_by_role("heading", name="Adams, Zed", exact=True))
    visible(added.locator(".status-badge", has_text="New Member"))
    visible(added.get_by_text("Adding this Member:"))
    visible(added.get_by_role("table", name="The Family's answers for this Member"))
    # The panels fetched so far stay; each id is its tab's own.
    assert page.locator("[role=tabpanel][data-tab-loaded]").count() == 4
    assert page.evaluate(
        "[...document.querySelectorAll('[id]')].map(n => n.id)"
        ".every((id, i, all) => all.indexOf(id) === i)"
    )
    assert_clean(page, errors)


@pytest.mark.parametrize("width", [1280, 390, 320])
def test_the_registration_date_is_a_record_fact_when_there_is_one(
    page, component_origin, width
):
    """It follows the envelope number on the heading's line (#3306); a Family
    without one has no words for it. The panels' tests fit the same line."""
    errors = watch(page)
    page.set_viewport_size({"width": width, "height": 844})
    for path, shown in ((TAB["family"], True), (ADMIN, False)):
        page.goto(component_origin + path)
        line = page.locator(".data-line")
        visible(line)
        text = " ".join(line.inner_text().split())
        fact = " · Registration date May 6, 2001" if shown else ""
        assert f"Envelope number 101{fact} · Last portal action:" in text
        assert ("Registration date" in text) is shown
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_clean(page, errors)


@pytest.mark.parametrize("key", ["family", "member-1", "member-2", "member-7"])
def test_census_panels_are_accessible_and_fit_a_phone(
    page, component_origin, axe_source, key
):
    """A direct load opens the tab; axe finds nothing; no link sentence
    (#3180); the panel lays out cleanly, with no sideways page scroll, at
    1280, 390 and 320 px."""
    errors = watch(page)
    page.goto(component_origin + TAB[key])
    has_attribute(page.locator(f"#family-tabs-tab-{key}"), "aria-selected", "true")
    panel = page.locator(f"#family-tabs-panel-{key}")
    visible(panel.locator(f"#hub-{key}-heading"))
    assert panel.get_by_role("link").count() == 0
    details = panel.locator("details.hub-unchanged")
    if details.count():
        details.locator("summary").click()
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    assert_panel_layout(page, panel)
    assert_clean(page, errors)


def assert_panel_layout(page, panel):
    """At a desktop, a phone and the narrowest width Admin pages support
    (320 px, Stewardship UX conventions), the panel's parts stack cleanly,
    with room between the last of them and the footer (LAYOUT), and the
    page never scrolls sideways."""
    for width in (1280, 390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        assert panel.evaluate(LAYOUT, FOOTER_GAP) == [], width
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        ), width


def test_a_member_parishsoft_added_later_shows_a_joined_tab(
    page, component_origin, axe_source
):
    """#2319: a Member ParishSoft added after the Family answered has a tab
    named from ParishSoft, its mark and note, and no census part; the panel
    is accessible and fits a 390 px and a 320 px phone."""
    errors = watch(page)
    page.goto(component_origin + HUB_JOINED)
    joined = tab(page, "Cole, Ida")
    has_attribute(joined, "aria-selected", "true")
    panel = page.get_by_role("tabpanel", name="Cole, Ida")
    visible(panel.get_by_role("heading", name="Cole, Ida (DUID 9)", exact=True))
    badge = "Joined in ParishSoft after the Family opened the form"
    visible(panel.locator(".status-badge", has_text=badge))
    visible(panel.get_by_text("that form did not ask about them", exact=False))
    assert panel.get_by_role("table").count() == 0
    assert panel.get_by_role("link", name="Open Census changes").count() == 0
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    # The long mark wraps inside its badge (#3483), which stays in the panel.
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        ), width
        box = panel.locator(".status-badge").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width, width
    assert_clean(page, errors)


def test_testing_records_carry_the_notice_above_the_tabs(
    page, component_origin, axe_source
):
    """#3151: while the hub shows a Testing rehearsal's records, the shared
    warning notice sits above the tabs; the page is accessible and fits a
    320 px phone, the notice wrapping inside it. (This page's rows are drawn
    without their worklist, so without actions; the real page's actions on
    Testing rows are
    ``test_testing_review_actions_postgresql.py``'s
    ``test_the_hub_decides_testing_items``.)"""
    errors = watch(page)
    page.goto(component_origin + HUB_TESTING)
    notice = page.locator("p.notice.notice-warning[data-testing-answers]")
    visible(notice)
    assert "going live deletes it" in notice.inner_text()
    assert "Nothing is written to ParishSoft." in notice.inner_text()
    tablist = page.get_by_role("tablist", name="Family information")
    assert notice.bounding_box()["y"] < tablist.bounding_box()["y"]
    panel = page.get_by_role("tabpanel", name="Family")
    visible(panel.get_by_role("table", name="Changed fields", exact=True))
    assert panel.locator(".table-actions").count() == 0
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    page.set_viewport_size({"width": 320, "height": 640})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    box = notice.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 320
    assert_clean(page, errors)
