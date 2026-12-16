"""The Family form's step bar and primary button in forced colours (#3093).

Forced colours (Windows High Contrast) repaint every background as the
window's Canvas and every button alike. The step bar's segments, drawn as
backgrounds, keep system colours instead (done CanvasText, current Highlight
with an outline, later GrayText), and the primary button keeps a 2 px edge,
so neither the bar nor the primary action depends on author colours
(UI-A-001, WCAG 1.4.11; UI-A-006; UI-A-005 for the segments' focus ring).

All three engines emulate forced colours at the pinned Playwright (1.65.3),
so each check asserts that the emulation took effect and can never pass
vacuously, rather than tolerating an engine that ignores it.
"""

import pytest

from .keyboard import tab_to_next, tab_to_previous
from .test_family_pages import next_page, paged_form
from .test_family_response import expect, prepare, review, show

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The system colours as this engine computes them in forced colours, read
# from a probe, and each step segment's bar: its state class, background
# colour, height, shadow and outline.
SEGMENTS = """() => {
  const probe = document.createElement('span');
  document.body.append(probe);
  const system = Object.fromEntries(
    ['Canvas', 'CanvasText', 'Highlight', 'GrayText'].map((name) => {
      probe.style.color = name;
      return [name, getComputedStyle(probe).color];
    }));
  probe.remove();
  const bars = [...document.querySelectorAll('.family-track button')].map((b) => {
    const bar = getComputedStyle(b, '::before');
    return {state: b.className.match(/family-track-(done|current|todo)/)[1],
            background: bar.backgroundColor, height: parseFloat(bar.height),
            shadow: bar.boxShadow,
            outline: [bar.outlineStyle, parseFloat(bar.outlineWidth),
                      bar.outlineColor]};
  });
  return {system, bars};
}"""

# A button's four edges: [style, width in px, colour] for each side.
EDGES = """(e) => { const s = getComputedStyle(e);
  return ['Top', 'Right', 'Bottom', 'Left'].map((side) => [
    s[`border${side}Style`], parseFloat(s[`border${side}Width`]),
    s[`border${side}Color`]]); }"""


def forced(page, origin, width=390):
    """Open the form at ``width`` in forced colours, checking that the
    engine applied them (so no check below can pass without them)."""
    page.set_viewport_size({"width": width, "height": 844})
    page.emulate_media(forced_colors="active")
    prepare(page, origin, form=paged_form())
    assert page.evaluate("matchMedia('(forced-colors: active)').matches")


@pytest.fixture
def opened(page, component_origin):
    """The form in forced colours on its second page, so the bar has a done,
    a current and later segments."""
    forced(page, component_origin)
    next_page(page)
    expect(page.locator(".family-track-current")).to_have_attribute(
        "aria-current", "step"
    )
    return page


def test_every_segment_is_drawn_in_its_states_system_colour(opened):
    """UI-A-001 (WCAG 1.4.11): each segment's bar shows against Canvas in
    its own system colour, the current one outlined as well (UI-A-006)."""
    found = opened.evaluate(SEGMENTS)
    system, bars = found["system"], found["bars"]
    # The four system colours differ in this engine, so the checks below
    # tell the states apart.
    assert len(set(system.values())) == 4, system
    expected = {
        "done": system["CanvasText"],
        "current": system["Highlight"],
        "todo": system["GrayText"],
    }
    assert {bar["state"] for bar in bars} == set(expected), bars
    for bar in bars:
        assert bar["background"] == expected[bar["state"]], bar
        assert bar["height"] > 0, bar
        # The bar's author ring is cleared, as forced-color-adjust: none
        # would otherwise keep it.
        assert bar["shadow"] == "none", bar
        if bar["state"] == "current":
            assert bar["outline"] == ["solid", 2, system["CanvasText"]], bar
        else:
            assert bar["outline"][0] == "none", bar


def test_a_focused_segment_keeps_its_focus_ring(opened):
    """UI-A-005: keyboard focus on a segment stays visible, and its tooltip
    has an edge, so it never runs into the page beneath."""
    segment = opened.locator(".family-track button").first
    segment.focus()
    tab_to_previous(opened)
    tab_to_next(opened)
    expect(segment).to_be_focused()
    style, width, tip = segment.evaluate(
        """(b) => { const s = getComputedStyle(b), t = getComputedStyle(b, '::after');
          return [s.outlineStyle, parseFloat(s.outlineWidth),
                  [t.display, t.borderTopStyle, parseFloat(t.borderTopWidth)]]; }"""
    )
    assert style != "none" and width >= 2
    assert tip == ["block", "solid", 1]


def test_the_primary_button_has_the_thicker_edge(opened):
    """UI-R-020, UI-A-006: on a form page Next is marked by a 2 px edge,
    not only a colour, while Back and Cancel and sign out keep 1 px; every edge shows
    against Canvas."""
    nav = opened.locator(".family-nav")
    canvas = opened.evaluate(SEGMENTS)["system"]["Canvas"]
    widths = {}
    for name in ("Back", "Cancel and sign out", "Next"):
        edges = nav.get_by_role("button", name=name, exact=True).evaluate(EDGES)
        assert all(style == "solid" and ink != canvas for style, _, ink in edges)
        assert len({width for _, width, _ in edges}) == 1, (name, edges)
        widths[name] = edges[0][1]
    assert widths == {"Back": 1, "Cancel and sign out": 1, "Next": 2}


def test_review_marks_submit_and_its_bar(page, component_origin):
    """On Review, Submit is the primary action (2 px edge beside the 1 px of
    Back to edit and of Cancel and sign out, the quiet link ending the
    content, #3087) and the bar's Review segment is the Highlight one."""
    forced(page, component_origin)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    review(page)
    nav = page.locator(".family-nav")
    submit = nav.get_by_role("button", name="Submit to Sample Parish")
    back = nav.get_by_role("button", name="Back to edit")
    cancel = page.locator("#family-cancel").get_by_role(
        "button", name="Cancel and sign out"
    )
    assert {width for _, width, _ in submit.evaluate(EDGES)} == {2}
    assert {width for _, width, _ in back.evaluate(EDGES)} == {1}
    assert {width for _, width, _ in cancel.evaluate(EDGES)} == {1}
    found = page.evaluate(SEGMENTS)
    last = found["bars"][-1]
    assert last["state"] == "current"
    assert last["background"] == found["system"]["Highlight"]
    assert {bar["state"] for bar in found["bars"][:-1]} == {"done"}
