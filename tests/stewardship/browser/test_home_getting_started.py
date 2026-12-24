"""Home's compact Getting started panel, hideable per browser (#3028).

Compact by default: one heading row, with the part of the campaign year
the current campaign is in, "You are here" in words, and All three parts,
a disclosure whose band below the row lists the year's three parts, the
same part marked; with no campaign, or no certain part, the row names the
three. Hide, right after the heading, collapses the panel to the heading
and the guide link in place (no reload, focus stays on the button, which
does not move; its name is "Hide Getting started", then "Show Getting
started") and each browser remembers it: home-start-v1.js applies a
remembered Hide while the page is parsed, before Next steps is drawn, so
nothing moves on load; with storage blocked the panel starts shown
(admin-portal spec "Home page"; ui-conventions "No layout shift",
"Disclosures").
"""

import pytest

from .home_overview_components import PATH
from .home_start_components import PARTS, STATES
from .test_charts import assert_clean, watch
from .test_family_response import expect
from .test_in_place import MARK, MARKED
from .waits import eventually

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
AXE = """async () => (await axe.run(document, {
  runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(({id,impact}) => ({id,impact}))"""
KEY = "pk-remember-hidden:home-getting-started"
PANEL = "[data-getting-started]"
TOGGLE = "[data-getting-started-toggle]"
BODY = "#getting-started-now"
BAND = "#getting-started-parts"
MORE = "[data-getting-started-more]"
HIDE = "Hide Getting started"
SHOW = "Show Getting started"
TITLES = {
    "before": "Before the campaign",
    "during": "During the campaign",
    "after": "After the campaign",
}
# A selector's box on the page (scroll included), rounded to whole pixels.
BOX = """(selector) => {
  const box = document.querySelector(selector).getBoundingClientRect();
  return [box.left, box.top + scrollY, box.width, box.height].map(Math.round);
}"""
# From the panel's top to Next steps' top: what a remembered Hide can move.
# Not Next steps' place on the page: the campaign facts above the panel show
# raw UTC times until the deferred scripts rewrite them, which can take a row
# off that strip at 320 px after the first frame (#3838).
GAP = f"""(() => {{
  const top = (selector) =>
    document.querySelector(selector).getBoundingClientRect().top;
  return top('[data-next-steps]') - top('{PANEL}');
}})()"""
# What follows the panel: Next steps, or with no campaign (no Next steps)
# the site footer; querySelector takes whichever comes first.
NEXT = "[data-next-steps], .site-footer"
# Records, once what follows the panel is parsed, whether Getting started's
# body was already hidden then: a remembered Hide applied before it.
WHEN_PARSED = f"""new MutationObserver((records, observer) => {{
  if (!document.querySelector('{NEXT}')) return;
  window.__hiddenWhenParsed = document.getElementById('getting-started-now').hidden;
  observer.disconnect();
}}).observe(document, {{childList: true, subtree: true}});"""
# Blocked browser storage (a private window, blocked site data).
NO_STORAGE = """Object.defineProperty(window, 'localStorage', {get() {
  throw new DOMException('blocked', 'SecurityError'); }});"""


def no_sideways_scroll(page):
    """The page is no wider than the window."""
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def focused_toggle(page):
    """Whether the Hide/Show button has the focus."""
    return page.evaluate(
        "document.activeElement?.hasAttribute('data-getting-started-toggle')"
    )


@pytest.mark.parametrize("state", list(STATES))
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_compact_panel_marks_each_states_part(
    page, component_origin, axe_source, width, scheme, state
):
    """Each campaign state's heading row marks its part in words, and All
    three parts opens in place to the three, the same part marked, without
    moving its button, and closes again; with no certain part the row names
    the three. Axe-clean, opened, with no sideways scroll, at 320 and 1366
    px in light and dark."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 768})
    errors = watch(page)
    page.goto(component_origin + STATES[state])
    panel = page.get_by_role("region", name="Getting started")
    expect(
        panel.get_by_role("link", name="Open the getting-started guide")
    ).to_be_visible()
    expect(panel.get_by_role("button", name=HIDE, exact=True)).to_be_visible()
    part = PARTS[state]
    if part is None:
        expect(panel.locator("[data-getting-started-parts]")).to_have_text(
            "Before the campaign · During the campaign · After the campaign"
        )
        expect(panel.locator(f"{MORE}, {BAND}, [aria-current]")).to_have_count(0)
        expect(panel).not_to_contain_text("You are here")
    else:
        here = panel.locator(".home-start-here")
        expect(here).to_have_attribute("data-phase", part)
        expect(here).to_contain_text(f"You are here: {TITLES[part]}")
        phases = panel.locator(".home-phases")
        expect(phases).to_be_hidden()
        more = panel.get_by_role("button", name="All three parts")
        expect(more).to_have_attribute("aria-expanded", "false")
        box = page.evaluate(BOX, MORE)
        page.evaluate(MARK)
        more.focus()
        page.keyboard.press("Enter")
        expect(phases).to_be_visible()
        expect(more).to_have_attribute("aria-expanded", "true")
        assert page.evaluate(BOX, MORE) == box
        assert page.evaluate(
            "document.activeElement?.hasAttribute('data-getting-started-more')"
        )
        assert page.evaluate(MARKED) == "kept"
        expect(phases.locator("> li")).to_have_count(3)
        current = phases.locator('[aria-current="step"]')
        expect(current).to_have_count(1)
        expect(current).to_have_attribute("data-phase", part)
        expect(current).to_contain_text(f"{TITLES[part]} You are here")
        assert no_sideways_scroll(page)
        page.evaluate(axe_source)
        assert page.evaluate(AXE) == [], state
        more.click()
        expect(phases).to_be_hidden()
        assert page.evaluate(BOX, MORE) == box
    assert no_sideways_scroll(page)
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == [], state
    assert_clean(page, errors)


@pytest.mark.parametrize("path", [PATH, STATES["none"]], ids=["part", "none"])
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_hide_and_show_act_in_place_and_are_remembered(
    page, component_origin, axe_source, width, scheme, path
):
    """Hide collapses the panel to the heading, the guide link and Show,
    closing All three parts, with no reload, the button where it was and
    still focused, and what follows no lower than before; the
    browser remembers it across a reload, and Show brings the row's part
    back and forgets it. The same with no campaign, where the row names
    the three parts and Hide controls that line alone."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 768})
    page.add_init_script(WHEN_PARSED)
    errors = watch(page)
    page.goto(component_origin + path)
    page.evaluate("localStorage.clear()")
    page.reload()
    assert page.evaluate("window.__hiddenWhenParsed") is False
    page.evaluate(MARK)
    panel = page.get_by_role("region", name="Getting started")
    toggle = page.locator(TOGGLE)
    expect(toggle).to_have_accessible_name(HIDE)
    expect(toggle).to_have_attribute("aria-expanded", "true")
    heading = page.evaluate(BOX, "#getting-started-heading")
    button = page.evaluate(BOX, TOGGLE)
    steps = page.evaluate(BOX, NEXT)
    with_part = path == PATH
    if with_part:
        # Open All three parts first: Hide closes it too.
        page.locator(MORE).click()
        expect(page.locator(BAND)).to_be_visible()
    else:
        expect(toggle).to_have_attribute("aria-controls", "getting-started-now")
        expect(panel.locator("[data-getting-started-parts]")).to_be_visible()
        expect(panel.locator(f"{MORE}, {BAND}")).to_have_count(0)
    # Hide, by keyboard so focus is the browser's own (a click does not
    # focus a button in WebKit).
    toggle.focus()
    page.keyboard.press("Enter")
    expect(page.locator(BODY)).to_be_hidden()
    expect(toggle).to_have_accessible_name(SHOW)
    expect(toggle).to_have_attribute("aria-expanded", "false")
    assert focused_toggle(page)
    # The toggle and everything before it stay put (ui-conventions
    # "Disclosures").
    assert page.evaluate(BOX, TOGGLE) == button
    assert page.evaluate(BOX, "#getting-started-heading") == heading
    if with_part:
        expect(page.locator(BAND)).to_be_hidden()
        expect(page.locator(MORE)).to_be_hidden()
    else:
        expect(panel.locator("[data-getting-started-parts]")).to_be_hidden()
    expect(panel.get_by_role("heading", name="Getting started")).to_be_visible()
    expect(
        panel.get_by_role("link", name="Open the getting-started guide")
    ).to_be_visible()
    expect(
        panel.locator(".home-start-here, [data-getting-started-parts]")
    ).to_be_hidden()
    # The panel is its heading row alone: what follows it is no lower than
    # with the band closed.
    assert page.evaluate(BOX, NEXT)[1] <= steps[1]
    assert page.evaluate(MARKED) == "kept"
    eventually(page, f"localStorage.getItem('{KEY}')", "hidden")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    # Remembered: hidden already when Next steps is parsed.
    page.reload()
    assert page.evaluate("window.__hiddenWhenParsed") is True
    expect(page.locator(BODY)).to_be_hidden()
    expect(toggle).to_have_accessible_name(SHOW)
    assert page.evaluate(BOX, TOGGLE) == button
    # Show, by Space, then by a click it hides and shows again.
    page.evaluate(MARK)
    toggle.focus()
    page.keyboard.press("Space")
    expect(page.locator(BODY)).to_be_visible()
    expect(toggle).to_have_accessible_name(HIDE)
    assert focused_toggle(page)
    assert page.evaluate(BOX, TOGGLE) == button
    assert page.evaluate(BOX, "#getting-started-heading") == heading
    if with_part:
        expect(page.locator(BAND)).to_be_hidden()
    assert page.evaluate(BOX, NEXT) == steps
    eventually(page, f"localStorage.getItem('{KEY}')", None)
    toggle.click()
    expect(page.locator(BODY)).to_be_hidden()
    toggle.click()
    expect(page.locator(BODY)).to_be_visible()
    assert page.evaluate(BOX, TOGGLE) == button
    assert page.evaluate(MARKED) == "kept"
    page.reload()
    assert page.evaluate("window.__hiddenWhenParsed") is False
    expect(page.locator(BODY)).to_be_visible()
    assert no_sideways_scroll(page)
    assert_clean(page, errors)


@pytest.mark.parametrize("width", [320, 1366])
def test_a_remembered_hide_moves_nothing_on_load(page, component_origin, width):
    """With Hide remembered, the panel is collapsed before Next steps is
    parsed, and once loaded Next steps is as far below the panel's top as at
    the first frame: the panel moved nothing after the page showed."""
    page.set_viewport_size({"width": width, "height": 768})
    page.goto(component_origin + PATH)
    page.evaluate(f"localStorage.setItem('{KEY}', 'hidden')")
    # GAP at the first frame after Next steps is parsed, and at load: the
    # same unless the panel changed height in between.
    page.add_init_script(
        WHEN_PARSED
        + f"""
        new MutationObserver((records, observer) => {{
          if (!document.querySelector('[data-next-steps]')) return;
          observer.disconnect();
          requestAnimationFrame(() => {{ window.__firstGap = {GAP}; }});
        }}).observe(document, {{childList: true, subtree: true}});"""
    )
    errors = watch(page)
    page.goto(component_origin + PATH)
    page.wait_for_load_state("load")
    assert page.evaluate("window.__hiddenWhenParsed") is True
    expect(page.locator(BODY)).to_be_hidden()
    eventually(page, "window.__firstGap !== undefined")
    first = page.evaluate("window.__firstGap")
    assert abs(page.evaluate(GAP) - first) <= 1
    assert_clean(page, errors)


def test_with_storage_blocked_it_starts_shown(page, component_origin):
    """With browser storage refused the panel starts shown, and Hide and
    Show still act in place, with no error."""
    page.add_init_script(NO_STORAGE)
    errors = watch(page)
    page.goto(component_origin + PATH)
    toggle = page.locator(TOGGLE)
    expect(page.locator(BODY)).to_be_visible()
    expect(toggle).to_have_accessible_name(HIDE)
    toggle.click()
    expect(page.locator(BODY)).to_be_hidden()
    expect(toggle).to_have_accessible_name(SHOW)
    toggle.click()
    expect(page.locator(BODY)).to_be_visible()
    assert_clean(page, errors)
