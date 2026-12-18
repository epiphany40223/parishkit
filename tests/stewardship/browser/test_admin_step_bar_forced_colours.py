"""The Admin steppers' step bar in forced colours (#3239).

Forced colours (Windows High Contrast) repaint every background as the
window's Canvas. The bar's segments, drawn as backgrounds, keep system
colours instead (done CanvasText, current Highlight with a 2 px CanvasText
outline, not done yet GrayText), so no segment is an invisible link that
still takes a click (UI-A-001, WCAG 1.4.11; UI-A-006), and each keeps its
focus ring (UI-A-005). On the converted pages stewardship-stepper.css
draws the bar, for the setup wizard (#3075) and the Campaign setup stepper
alike; both steppers are checked, since the setup wizard's bar shows every
state.

All three engines emulate forced colours at the pinned Playwright (1.65.3),
so each check asserts that the emulation took effect and can never pass
vacuously, rather than tolerating an engine that ignores it.
"""

import pytest

from . import stepper_components as stepper
from .keyboard import tab_to_next, tab_to_previous
from .setup_order_components import FAILED
from .waits import styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each stepper and the sheet that draws its bar: the setup wizard's Test
# email page (done, current, locked and blocked steps) and Campaign setup's
# Pages and emails (done, current and later steps).
PAGES = {
    FAILED: "stewardship-stepper.css",
    stepper.CONTENT: "stewardship-stepper.css",
}
# The step states each page's bar shows, so every state is checked.
STATES = {
    FAILED: {"done", "todo", "locked", "blocked"},
    stepper.CONTENT: {"done", "todo"},
}
# Marks the current segment done, as when the Admin goes back to a step
# already done (the fixtures' current steps are not done).
CURRENT_DONE = """(a) => a.classList.replace(
  a.className.match(/setup-track-(todo|locked|blocked)/)[0], 'setup-track-done')"""

# The system colours as this engine computes them in forced colours, read
# from a probe, the stepper sheets the page links, and each segment's bar:
# its state, whether it is the current one, background colour, height,
# shadow and outline.
SEGMENTS = """() => {
  const probe = document.createElement('span');
  document.body.append(probe);
  const system = Object.fromEntries(
    ['Canvas', 'CanvasText', 'Highlight', 'GrayText'].map((name) => {
      probe.style.color = name;
      return [name, getComputedStyle(probe).color];
    }));
  probe.remove();
  const sheets = [...document.styleSheets].map((s) => (s.href || '').split('/').pop())
    .filter((name) => /stepper/.test(name));
  const bars = [...document.querySelectorAll('.setup-track a')].map((a) => {
    const bar = getComputedStyle(a, '::before');
    return {state: a.className.match(/setup-track-(done|todo|locked|blocked)/)[1],
            current: a.classList.contains('setup-track-current'),
            background: bar.backgroundColor, height: parseFloat(bar.height),
            shadow: bar.boxShadow,
            outline: [bar.outlineStyle, parseFloat(bar.outlineWidth),
                      bar.outlineColor]};
  });
  return {system, sheets, bars};
}"""


def forced(page, origin, path):
    """Open ``path`` at 390 px in forced colours, checking that the engine
    applied them (so no check below can pass without them)."""
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(forced_colors="active", reduced_motion="reduce")
    page.goto(origin + path)
    visible(page.locator("main h1"))
    styled(page)
    assert page.evaluate("matchMedia('(forced-colors: active)').matches")


def check_bars(found, expected_states):
    """Each segment is in its state's system colour with its shadow cleared,
    and only the current one, in Highlight, is outlined in CanvasText."""
    system, bars = found["system"], found["bars"]
    # The four system colours differ in this engine, so the checks below
    # tell the states apart.
    assert len(set(system.values())) == 4, system
    assert {bar["state"] for bar in bars} == expected_states, bars
    assert [bar["current"] for bar in bars].count(True) == 1, bars
    for bar in bars:
        if bar["current"]:
            colour = system["Highlight"]
        elif bar["state"] == "done":
            colour = system["CanvasText"]
        else:
            colour = system["GrayText"]
        assert bar["background"] == colour, bar
        assert bar["height"] > 0, bar
        # The bar's author shadow (an edge, or the current step's accent
        # ring) is cleared, as forced-color-adjust: none would keep it.
        assert bar["shadow"] == "none", bar
        if bar["current"]:
            assert bar["outline"] == ["solid", 2, system["CanvasText"]], bar
        else:
            assert bar["outline"][0] == "none", bar


@pytest.mark.parametrize("path", sorted(PAGES))
def test_every_segment_is_drawn_in_its_states_system_colour(
    page, component_origin, path
):
    """UI-A-001 (WCAG 1.4.11): each segment shows against Canvas in its own
    system colour, the current one outlined as well (UI-A-006), from the
    sheet that draws that stepper."""
    forced(page, component_origin, path)
    found = page.evaluate(SEGMENTS)
    assert PAGES[path] in found["sheets"], found["sheets"]
    check_bars(found, STATES[path])


@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_done_current_step_stays_highlighted(page, component_origin, path):
    """Back on a step already done, the current segment is still the
    Highlight one, not CanvasText like the other done steps."""
    forced(page, component_origin, path)
    page.locator(".setup-track .setup-track-current").evaluate(CURRENT_DONE)
    found = page.evaluate(SEGMENTS)
    current = [bar for bar in found["bars"] if bar["current"]]
    assert [bar["state"] for bar in current] == ["done"]
    check_bars(found, {bar["state"] for bar in found["bars"]})


@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_focused_segment_keeps_its_focus_ring(page, component_origin, path):
    """UI-A-005: keyboard focus on a segment stays visible, and its tooltip
    has an edge, so it never runs into the page beneath."""
    forced(page, component_origin, path)
    segment = page.locator(".setup-track a").first
    segment.focus()
    tab_to_next(page)
    tab_to_previous(page)
    visible(segment)
    assert segment.evaluate("(a) => a === document.activeElement")
    style, width, tip = segment.evaluate(
        """(a) => { const s = getComputedStyle(a), t = getComputedStyle(a, '::after');
          return [s.outlineStyle, parseFloat(s.outlineWidth),
                  [t.display, t.borderTopStyle, parseFloat(t.borderTopWidth)]]; }"""
    )
    assert style != "none" and width >= 2
    assert tip == ["block", "solid", 1]
