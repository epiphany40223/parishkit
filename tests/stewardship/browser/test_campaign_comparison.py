"""The Campaign comparison page (#1018) in a browser.

The page is served by ``comparison_components``. It must pass the automated
accessibility checks, fit a phone and a laptop without scrolling sideways,
give each headline tile its full wording as its accessible text, and
explain a "—" with a keyboard-reachable toggletip. Its charts (slice 5)
draw under the real CSP with no text drawn over other text and nothing cut
off at either width, and Compare on day changes the day in place without
moving the control under the pointer. The pledge distribution shows one
year at a time, chosen in place by its year selector (#1221), and the data
notes start closed and open on request (#1161).
"""

import re

import pytest

from .comparison_components import DAY_5, FIRST_DAY, PAGE
from .test_charts import assert_clean, watch
from .test_components import axe_violations
from .test_dark_scheme import DARK_ADMIN, rgb

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

PAGES = [
    "/campaign-comparison",
    "/campaign-comparison-crowded",
    "/campaign-comparison-empty",
]
# The charts each page draws: three day by day, two final results and every
# year's pledge bands with Financial stewardship; without it, two and one.
# Each year's bands pane is laid out, hidden unless chosen, so its chart is
# drawn at once (#1221): four on the first page, and seven when crowded,
# whose oldest year has an older band set and so no chart.
CHARTS = {
    "/campaign-comparison": 9,
    "/campaign-comparison-crowded": 12,
    "/campaign-comparison-empty": 3,
}
DRAWN = CHARTS["/campaign-comparison"]
MARK = "document.querySelector('h1').dataset.mark = 'kept'"
MARKED = "document.querySelector('h1').dataset.mark"
# Every pair of text boxes in each drawn chart that overlap by more than a
# pixel, and every text box or chart that reaches past its view's edges
# (cut off, or making the panel scroll). Vega draws axis labels, titles,
# legend labels and the charts' own labels all as SVG text.
COLLISIONS = """() => {
  const found = [];
  for (const view of document.querySelectorAll("[data-chart-view]")) {
    const edge = view.getBoundingClientRect();
    const svg = view.querySelector("svg");
    if (!svg) continue;  // Not drawn yet: in a closed disclosure.
    const frame = svg.getBoundingClientRect();
    if (frame.left < edge.left - 1 || frame.right > edge.right + 1) {
      found.push(["chart wider than its view", view.dataset.chartTitle]);
    }
    // Vega hides an axis label that would overlap another (labelOverlap)
    // by making it transparent, so only text that is drawn counts.
    const drawn = (text) => text.textContent.trim()
      && Number(getComputedStyle(text).opacity) > 0
      && text.getAttribute("opacity") !== "0"
      && text.getAttribute("fill-opacity") !== "0";
    // A label's halo (#2298) is a stroked copy drawn under it, so it is
    // checked for being cut off but not for overlapping its own label.
    const boxes = [...svg.querySelectorAll("text")]
      .filter(drawn)
      .map((text) => [
        text.textContent, text.getBoundingClientRect(), text.hasAttribute("stroke"),
      ]);
    for (const [name, box] of boxes) {
      if (box.left < frame.left - 1 || box.right > frame.right + 1
          || box.top < frame.top - 1 || box.bottom > frame.bottom + 1) {
        found.push(["cut off", view.dataset.chartTitle, name]);
      }
    }
    boxes.forEach(([a, one, haloA], index) => {
      boxes.slice(index + 1).forEach(([b, two, haloB]) => {
        if (a === b && haloA !== haloB) return;
        const wide = Math.min(one.right, two.right) - Math.max(one.left, two.left);
        const tall = Math.min(one.bottom, two.bottom) - Math.max(one.top, two.top);
        if (wide > 1 && tall > 1) found.push([view.dataset.chartTitle, a, b]);
      });
    });
  }
  return found;
}"""

# Each pledge bands chart's drawn segment labels (#1266): for each, its
# lines and the pixels it has to spare inside its own segment on the left
# and on the right (negative when it spills out). A label is drawn only
# where its segment is wide enough, so none should spill.
BAND_LABELS = """() => [...document.querySelectorAll(
  "[data-chart^='comparison-bands'] [data-chart-view] svg")].flatMap((svg) => {
    const segments = [...svg.querySelectorAll("g.mark-rect.role-mark path")]
      .map((path) => path.getBoundingClientRect());
    return [...svg.querySelectorAll("g.mark-text.role-mark text")]
      .filter((text) => text.textContent.trim())
      .map((text) => {
        const box = text.getBoundingClientRect();
        const middle = [(box.left + box.right) / 2, (box.top + box.bottom) / 2];
        const own = segments.find((r) => r.left <= middle[0] && middle[0] <= r.right
          && r.top <= middle[1] && middle[1] <= r.bottom);
        return [text.textContent, own ? box.left - own.left : -1,
                own ? own.right - box.right : -1];
      });
  })"""


def expect(locator):
    """Load the optional browser assertion library only after explicit opt-in."""
    from playwright.sync_api import expect as browser_expect

    return browser_expect(locator)


@pytest.mark.parametrize("path", PAGES)
@pytest.mark.parametrize("width", [320, 1280])
def test_page_is_accessible_and_fits(page, component_origin, axe_source, path, width):
    """No axe violation and no sideways page scroll; tables scroll in place.

    The checks run again with the data notes open and the oldest year's
    pledge bands chosen, so a hidden pane's content is checked shown too.
    """
    page.set_viewport_size({"width": width, "height": 900})
    errors = watch(page)
    page.goto(component_origin + path)
    rendered = page.locator("[data-chart][data-chart-state=rendered]")
    expect(rendered).to_have_count(CHARTS[path])
    for opened in (False, True):
        if opened:
            page.locator("details.comparison-notes > summary").click()
            select = page.locator("#band-year")
            if select.count():
                oldest = select.locator("option").last.get_attribute("value")
                select.select_option(oldest)
                expect(page.locator(f"#bands-{oldest}")).to_be_visible()
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        # The published infographic's lessons: at phone width no label is
        # drawn over another, and no chart or label runs past its panel.
        assert page.evaluate(COLLISIONS) == []
        labels = page.evaluate(BAND_LABELS)
        assert all(left >= 0 and right >= 0 for _, left, right in labels), labels
        assert axe_violations(page, axe_source) == []
    assert_clean(page, errors)


def test_dark_mode_draws_the_page_and_its_charts_dark(
    page, component_origin, axe_source
):
    """A browser set to dark mode gets the Admin dark scheme (#1264).

    Campaign comparison is an Admin page like any other, so its panels take
    the dark tokens, and so do its charts (slice 2; test_chart_scheme.py
    checks every chart page): their axis labels are the dark muted ink.
    """
    page.emulate_media(color_scheme="dark")
    page.goto(component_origin + "/campaign-comparison")
    expect(page.locator("[data-chart][data-chart-state=rendered]")).to_have_count(DRAWN)
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == (
        "dark"
    )
    # The chart's panel, whose header holds its heading (#2759).
    heading = page.locator("#comparison-families-heading")
    panel = heading.locator("xpath=ancestor::section[1]")
    assert panel.evaluate("e => getComputedStyle(e).backgroundColor") == rgb(
        DARK_ADMIN["paper"]
    )
    # The axis labels use the dark scheme's muted ink.
    label = page.locator("[data-chart-view] svg g.role-axis-label text").first
    assert label.evaluate("e => e.getAttribute('fill')") == DARK_ADMIN["muted"]
    assert axe_violations(page, axe_source) == []


# For each chart matching a selector: whether its summary is its view's
# description yet takes no room on the page (a chart that draws its values
# shows no caption repeating them).
HIDDEN_SUMMARIES = """(selector) =>
  [...document.querySelectorAll(selector)].map((chart) => {
  const view = chart.querySelector("[data-chart-view]");
  const caption = document.getElementById(view.getAttribute("aria-describedby"));
  return Boolean(caption && caption.closest("[data-chart]") === chart
    && caption.textContent.trim() && caption.getBoundingClientRect().width <= 1);
})"""


def hidden_summaries(page, selector):
    """True when every chart matching ``selector`` hides its own summary."""
    found = page.evaluate(HIDDEN_SUMMARIES, selector)
    return bool(found) and all(found)


def test_charts_show_each_year_and_their_exact_values(page, component_origin):
    """The lines, end labels, day rule, tooltips and tables of the charts.

    The day-by-day charts keep their Exact values tables; the final results
    and pledge bands draw their figures in the chart instead (#1266).
    """
    errors = watch(page)
    page.goto(component_origin + "/campaign-comparison")
    expect(page.locator("[data-chart][data-chart-state=rendered]")).to_have_count(DRAWN)
    families = page.locator("[data-chart='comparison-families-spec']")
    view = families.locator("[data-chart-view]")
    assert view.get_attribute("aria-label") == "Families responded by campaign day"
    summary = families.locator("#" + view.get_attribute("aria-describedby"))
    assert summary.inner_text() == (
        "Families responded by campaign day, day 1 being each campaign's first "
        "invitation day. On day 12: 2027 (so far) 270; 2026 (last year) 240; "
        "2025–2026 average 230."
    )
    texts = families.locator("svg text").all_text_contents()
    # The grey years are labelled at their lines' ends; the day is marked.
    assert "2025" in texts and "2024" in texts and "Day 12" in texts
    for name in ("2027 (so far)", "2026 (last year)", "Prior-years average"):
        assert name in texts
    # Pointing anywhere over the plot, not just at a line, picks that day:
    # one tooltip lists every line's value (and date) on it. Here the
    # pointer is on the day 12 rule, halfway up the plot (the mouse moves
    # in the viewport, so the chart is scrolled into it first).
    view.scroll_into_view_if_needed()
    rule = families.locator("svg g.mark-rule.role-mark line").first.bounding_box()
    page.mouse.move(rule["x"] + 1, rule["y"] + rule["height"] / 2)
    tooltip = page.locator("#vg-tooltip-element")
    expect(tooltip).to_be_visible()
    expect(tooltip.locator("h2")).to_have_text("Day 12")
    for text in (
        "2027 (so far)",
        "270 · ",
        "2026 (last year)",
        "240 · ",
        "Prior-years average",
        "230",
    ):
        expect(tooltip).to_contain_text(text)
    # Leaving the chart hides it again.
    page.mouse.move(0, 0)
    expect(tooltip).to_be_hidden()
    # The exact values: one row per day, current campaign first.
    table = page.locator("[data-chart='comparison-families-spec'] + .chart-table")
    table.locator("summary").click()
    headings = table.locator("thead th").all_text_contents()
    assert headings == [
        "Day",
        "2027 (so far)",
        "2026 (last year)",
        "Prior-years average",
        "2024 (partial)",
        "2025",
    ]
    rows = table.locator("tbody tr")
    expect(rows).to_have_count(40)
    # Day 40: 2026 and 2025 ended there; 2024 stopped on day 9.
    assert rows.nth(39).locator("td").all_text_contents() == [
        "40",
        "—",
        "900",
        "890",
        "—",
        "880",
    ]
    # The final results mark this campaign's bar as so far, and each bar
    # carries its figure, so no Exact values table follows (#1266).
    finals = page.locator("[data-chart='comparison-final-families-spec']")
    finals_text = finals.locator("svg text").all_text_contents()
    assert "2027 (so far)" in finals_text and "880" in finals_text
    # The figure is heard from its bar's name, not again from its label.
    drawn = finals.locator("svg g.mark-rect.role-mark").nth(1).locator("path")
    assert any(
        "880" in (name or "")
        for name in drawn.evaluate_all(
            "(paths) => paths.map((p) => p.getAttribute('aria-label'))"
        )
    )
    assert finals.locator("svg g.mark-text.role-mark").evaluate_all(
        "(groups) => groups.map((g) => g.getAttribute('aria-hidden'))"
    ) == ["true", "true"]
    expect(
        page.locator("[data-chart^='comparison-final-'] + .chart-table")
    ).to_have_count(0)
    # Those values are drawn, so no chart summary is shown to repeat them;
    # each stays its view's description (ui-conventions: Charts).
    assert hidden_summaries(page, "[data-chart^='comparison-final-']")
    # Pointing beside a short bar, on its year's row, still reads its value.
    finals.scroll_into_view_if_needed()
    row = finals.locator("svg g.mark-rect.role-mark").first.locator("path").last
    box = row.bounding_box()
    page.mouse.move(box["x"] + box["width"] - 4, box["y"] + box["height"] / 2)
    expect(tooltip).to_be_visible()
    expect(tooltip).to_contain_text("2027 (so far)")
    page.mouse.move(0, 0)
    # This campaign's pledge bands, two 100% stacked bars (#1221): a wide
    # band's segment carries its Families or dollars over its share (band
    # 1: 30 Families, 13%), every band's legend entry has both bars'
    # figures (band 1's $9,000.00 is too narrow a segment to label at this
    # width), and each segment's name says them; no exact-values table
    # follows the chart, since the band table under it lists them (#1266).
    bands = page.locator("[data-chart='comparison-bands-spec']")
    lines = bands.locator("svg tspan").all_text_contents()
    assert "30" in lines and "13%" in lines
    assert "30 Families (13%)" in lines and "$9,000.00 (4.3%)" in lines
    segment = bands.locator("svg g.mark-rect.role-mark path").first
    assert segment.get_attribute("aria-label") == (
        "Families, Under $250: 30, 13% of pledging Families"
    )
    expect(page.locator("#bands-current .chart-table")).to_have_count(0)
    assert hidden_summaries(page, "[data-chart='comparison-bands-spec']")
    assert_clean(page, errors)


def test_the_first_day_is_a_dot_on_the_chart_and_in_its_key(page, component_origin):
    """One day makes no line, so this campaign is a dot on each day-by-day
    chart, and its symbol in the key has the dot; the others' have none
    (#4087)."""
    errors = watch(page)
    page.goto(component_origin + FIRST_DAY)
    expect(page.locator("[data-chart][data-chart-state=rendered]")).to_have_count(DRAWN)
    for key in ("families", "percent", "pledged"):
        svg = page.locator(f"[data-chart='comparison-{key}-spec'] svg")
        dot = svg.locator("g.mark-symbol.role-mark").first.locator("path")
        expect(dot).to_have_count(1)
        assert dot.get_attribute("opacity") == "1"
        # Vega writes the dot's circle as curves ("C"); a plain line has none.
        symbols = svg.locator("g.role-legend-symbol path").evaluate_all(
            "(paths) => paths.map((path) => path.getAttribute('d').includes('C'))"
        )
        assert symbols == [True, False, False, False]
        accent = svg.locator("g.role-legend-symbol path").first
        assert dot.get_attribute("fill") == accent.get_attribute("stroke")
    assert page.evaluate(COLLISIONS) == []
    assert_clean(page, errors)


def test_compare_on_day_changes_the_day_in_place(page, component_origin):
    """Compare on day swaps the report without a reload or a layout shift.

    The control stays where it was under the pointer, the reader keeps
    their place, focus stays on Compare, the address names the day, and
    the tiles, charts and tables show day 5.
    """
    page.set_viewport_size({"width": 1280, "height": 900})
    errors = watch(page)
    page.goto(component_origin + PAGE)
    expect(page.locator("[data-chart][data-chart-state=rendered]")).to_have_count(DRAWN)
    page.evaluate(MARK)
    field = page.get_by_label("Compare on day")
    button = page.get_by_role("button", name="Compare", exact=True)
    assert field.get_attribute("min") == "1" and field.get_attribute("max") == "12"
    # Scroll at once: WebKit animates a wheel scroll, so reading scrollY
    # right after one catches it partway and the later check sees it land.
    page.evaluate("window.scrollTo(0, 120)")
    scrolled = page.evaluate("window.scrollY")
    assert scrolled == 120
    before = button.bounding_box()
    field.fill("5")
    with page.expect_request(
        lambda request: request.url.endswith(DAY_5) and request.method == "GET"
    ):
        button.click()
    page.wait_for_url(component_origin + DAY_5 + "#comparison-report")
    report = page.locator("#comparison-report")
    expect(report.locator("p").first).to_contain_text("Day 5 of Stewardship 2027")
    expect(page.locator("[data-chart][data-chart-state=rendered]")).to_have_count(DRAWN)
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate("window.scrollY") == scrolled
    assert button.bounding_box() == before
    assert page.evaluate("document.activeElement.textContent.trim()") == "Compare"
    assert field.input_value() == "5"
    families = page.locator("[data-chart='comparison-families-spec']")
    assert "Day 5" in families.locator("svg text").all_text_contents()
    expect(families.locator("figcaption")).to_contain_text("On day 5:")
    assert_clean(page, errors)


def test_year_selector_shows_one_years_pledge_bands_in_place(page, component_origin):
    """One pledge distribution chart and table, for the year chosen (#1221).

    The selector lists this campaign and each imported year, newest first,
    and starts on this campaign. Choosing a year shows its chart, already
    drawn to the panel's width, its table and its quartile line in place:
    no request, nothing on the page moves, focus stays on the selector. The
    choice stays through Compare on day.
    """
    page.set_viewport_size({"width": 1280, "height": 900})
    errors = watch(page)
    sent = []
    page.on("request", lambda request: sent.append(request.url))
    page.goto(component_origin + PAGE)
    expect(page.locator("[data-chart][data-chart-state=rendered]")).to_have_count(DRAWN)
    select = page.get_by_label("Year", exact=True)
    assert [text.strip() for text in select.locator("option").all_text_contents()] == [
        "Stewardship 2027 (so far)",
        "2026",
        "2025",
        "2024",
    ]
    expect(select).to_have_value("current")
    current, last_year = page.locator("#bands-current"), page.locator("#bands-2026")
    expect(current).to_be_visible()
    expect(last_year).to_be_hidden()
    # Exactly one chart and one band table are shown.
    expect(page.locator(".band-pane:visible")).to_have_count(1)
    page.evaluate(MARK)
    select.scroll_into_view_if_needed()
    scrolled = page.evaluate("window.scrollY")
    at = select.bounding_box()
    below = page.locator("#numbers-heading").bounding_box()
    sent.clear()
    select.focus()
    select.select_option("2026")
    expect(last_year).to_be_visible()
    expect(current).to_be_hidden()
    expect(last_year.locator("#bands-2026-caption")).to_contain_text(
        "2026: first quartile $400.00"
    )
    assert sent == []
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate("window.scrollY") == scrolled
    assert select.bounding_box() == at
    assert page.locator("#numbers-heading").bounding_box() == below
    assert page.evaluate("document.activeElement.id") == "band-year"
    # Drawn to its panel's width while it was hidden.
    view = last_year.locator("[data-chart-view]")
    width = view.evaluate("e => e.clientWidth")
    drawn = float(view.locator("svg").get_attribute("width"))
    assert width > 300 and abs(drawn - width) <= 1
    expect(view).to_have_attribute("aria-label", "Pledge bands, 2026")
    # Compare on day keeps the chosen year (and the open data notes).
    page.locator("details.comparison-notes > summary").click()
    page.get_by_label("Compare on day").fill("5")
    with page.expect_request(lambda request: request.url.endswith(DAY_5)):
        page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.locator("#comparison-report p").first).to_contain_text("Day 5 of")
    expect(select).to_have_value("2026")
    expect(page.locator("#bands-2026")).to_be_visible()
    expect(page.locator("#bands-current")).to_be_hidden()
    expect(page.locator("#comparison-notes")).to_have_attribute("open", "")
    expect(page.locator("[data-chart][data-chart-state=rendered]")).to_have_count(DRAWN)
    assert_clean(page, errors)


def test_a_year_with_older_bands_shows_its_note_in_place(page, component_origin):
    """The older band set's note takes the chart's place; nothing moves."""
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + "/campaign-comparison-crowded")
    select = page.get_by_label("Year", exact=True)
    below = page.locator("#numbers-heading").bounding_box()
    select.select_option("2020")
    pane = page.locator("#bands-2020")
    expect(pane).to_be_visible()
    expect(pane).to_contain_text("import the year again to compare its bands")
    expect(pane.locator("[data-chart]")).to_have_count(0)
    assert page.locator("#numbers-heading").bounding_box() == below


def test_compare_on_day_refuses_a_day_past_the_last_complete_one(
    page, component_origin
):
    """The browser holds a day out of range at the field; nothing is sent."""
    page.goto(component_origin + "/campaign-comparison")
    field = page.get_by_label("Compare on day")
    sent = []
    page.on("request", lambda request: sent.append(request.url))
    for value in ("13", "0", "2.5"):
        field.fill(value)
        page.get_by_role("button", name="Compare", exact=True).click()
        assert field.evaluate("e => e.validity.valid") is False
    field.blur()
    assert field.get_attribute("aria-invalid") == "true"
    assert not [url for url in sent if "day=" in url]


@pytest.mark.parametrize("width", [1280, 320])
def test_tiles_carry_their_full_wording(page, component_origin, width):
    """Each tile reads its label, value and comparison lines, arrows and
    words, in order, with nothing hidden but the arrows (the words say the
    direction, #1637) and no mouse-only tooltip (#1540); at 320 pixels the
    tiles stack and fit the window."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/campaign-comparison")
    expect(page.get_by_role("list", name="Headline figures")).to_be_visible()
    tiles = page.locator(".stat-tile")
    expect(tiles).to_have_count(5)
    families = tiles.first
    expect(families).to_have_text(
        "Families responded 270 Last year on day 12: 240 (↑ 12.5% more) "
        "2025–2026 average: 230 (↑ 17.4% more)"
    )
    assert families.get_attribute("title") is None
    hidden = page.locator(".stat-tile [aria-hidden=true]:not(.stat-bar)")
    assert set(hidden.all_inner_texts()) <= {"↑", "↓", "→"}
    assert hidden.count() > 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # The Annual pledges tile is whole dollars, rounded half up (#2090);
    # the median beside the average keeps its cents.
    expect(tiles.nth(2).locator(".stat-value")).to_have_text("$345,001")
    expect(tiles.nth(2)).to_contain_text("Last year on day 12: $")
    assert not re.search(r"\$[\d,]+\.\d\d", tiles.nth(2).inner_text())
    expect(tiles.nth(3)).to_contain_text("Median so far: $1,000.00")


def test_tables_and_notes(page, component_origin):
    """Every number, the pledge bands and escaped data notes are shown."""
    page.goto(component_origin + "/campaign-comparison")
    rows = page.locator("#numbers-caption").locator("xpath=..").locator("tbody tr")
    expect(rows).to_have_count(4)
    expect(rows.first.locator("th")).to_have_text("Stewardship 2027 (so far)")
    # The partial 2024 is unknown on day 12.
    expect(rows.nth(3).locator("td").nth(2)).to_have_text("—")
    expect(
        page.locator("caption", has_text="Stewardship 2027 (so far)")
    ).to_contain_text("median $1,000.00")
    # The data notes start closed (#1161) and open by their summary.
    notes = page.locator("details.comparison-notes")
    note = notes.get_by_text("Converted from <three> invented exports")
    expect(note).to_be_hidden()
    expect(notes).not_to_have_attribute("open", "")
    notes.locator("> summary").click()
    expect(note).to_be_visible()
    # Consolidated (#1161, 2026-10-13): the notes every year shares show
    # once, then each year only its own note, newest first.
    expect(note).to_have_count(1)
    expect(notes.get_by_text("Invented old system")).to_have_count(1)
    expect(notes.locator("h3")).to_have_text(
        ["Every imported year", "2026", "2025", "2024"]
    )
    expect(notes.locator("h3 + dl").nth(1)).to_have_text(
        "note.02Invented note for 2026 only"
    )
    # An Administrator manages the imported years on Past campaigns.
    expect(
        page.get_by_role(
            "link", name="Add, replace or remove imported years on Past campaigns"
        )
    ).to_have_attribute("href", "/admin/parish/past-campaigns/")


def test_the_table_explains_its_dashes_without_moving_the_downloads(
    page, component_origin
):
    """Each reason for a "—" shows once, after the download buttons (#3804).

    On day 12 the partial 2024 is past its file's last day; on day 5 it is
    not, so its line goes, and the buttons stay where they were.
    """
    page.set_viewport_size({"width": 1280, "height": 900})
    errors = watch(page)
    page.goto(component_origin + PAGE)
    lines = page.locator("#comparison-dash-reasons li")
    expect(lines).to_have_count(2)
    expect(lines.first).to_contain_text("2024: The file was made before")
    expect(lines.nth(1)).to_contain_text("Renewal for 2024: ")
    # From the table's end to the buttons, whatever the parts above do and
    # however the day's figures wrap the table's cells.
    gap = """() => document.querySelector("#comparison-download")
      .getBoundingClientRect().top - document.querySelector(
        "[aria-labelledby=numbers-caption]").getBoundingClientRect().bottom"""
    before = page.evaluate(gap)
    assert page.evaluate(
        """() => document.querySelector("#comparison-dash-reasons")
          .getBoundingClientRect().top >= document.querySelector(
            "#comparison-download").getBoundingClientRect().bottom"""
    )
    page.get_by_label("Compare on day").fill("5")
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.locator("#comparison-report p").first).to_contain_text("Day 5 of")
    expect(lines).to_have_count(1)
    expect(lines.first).to_contain_text("Renewal for 2024: ")
    assert abs(page.evaluate(gap) - before) <= 1
    assert_clean(page, errors)


def test_download_follows_the_day_shown(page, component_origin):
    """The download form posts the day the report shows, in the browser's zone.

    Its columns are the page's Every number headings (the downloads' own
    list, ``comparison_exports.headings``). After Compare on day refreshes
    the report in place, the form posts the new day (#1018, slice 6). The
    files hold days, not times, so the form asks for no time zone; it posts
    the browser's, unasked, before and after the refresh (#1161).
    """
    from django.urls import reverse

    from parishkit.stewardship.reports.comparison_exports import headings

    from .comparison_components import comparison

    page.set_viewport_size({"width": 1280, "height": 900})
    errors = watch(page)
    page.goto(component_origin + PAGE)
    table = page.locator("#numbers-caption").locator("xpath=..")
    shown = [text.strip() for text in table.locator("thead th").all_text_contents()]
    assert shown == headings(comparison())
    form = page.locator("#comparison-download")
    expect(form.locator("input[name=day]")).to_have_value("12")
    expect(page.locator("#comparison-timezone")).to_have_count(0)
    expect(form.get_by_label("Time zone", exact=True)).to_have_count(0)
    zone = form.locator("input[type=hidden][name=browser_timezone]")
    expect(zone).to_have_value("America/Los_Angeles")
    # The shared export row (#1679), the PDF summary first.
    assert form.locator(".export-buttons button").all_text_contents() == [
        "Export PDF",
        "Export XLSX",
        "Export CSV",
    ]
    page.get_by_label("Compare on day").fill("5")
    with page.expect_request(lambda request: request.url.endswith(DAY_5)):
        page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.locator("#comparison-report p").first).to_contain_text("Day 5 of")
    expect(form.locator("input[name=day]")).to_have_value("5")
    expect(zone).to_have_value("America/Los_Angeles")
    route = reverse("admin:campaign_comparison_export")
    page.route("**" + route, lambda found: found.fulfill(body="Queued"))
    with page.expect_request(lambda request: request.method == "POST") as sent:
        page.get_by_role("button", name="Export XLSX").click()
    body = sent.value.post_data
    assert sent.value.url.endswith(route)
    assert "day=5" in body and "format=xlsx" in body
    assert "browser_timezone=America%2FLos_Angeles" in body and "request_key=" in body
    assert_clean(page, errors)


def test_an_empty_comparison_says_what_is_missing(page, component_origin):
    """With no imported year the page says so, and shows no pledge tiles."""
    page.goto(component_origin + "/campaign-comparison-empty")
    expect(page.get_by_text("No past campaigns are imported")).to_be_visible()
    expect(
        page.get_by_role("link", name="Import them on Past campaigns")
    ).to_have_attribute("href", "/admin/parish/past-campaigns/")
    expect(page.locator(".stat-tile")).to_have_count(3)
    # The renewal "—" explains itself from the keyboard.
    button = page.locator(".stat-tile .tip-toggle")
    expect(button).to_have_count(1)
    button.focus()
    page.keyboard.press("Enter")
    expect(page.locator(".tip-note").first).to_have_text("No past year.")
