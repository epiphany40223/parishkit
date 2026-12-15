"""The shared tab component in forced colours (#1712; ui-conventions "Tabs").

The rest of the component's browser tests (test_tabs.py) run in Chromium and
WebKit. This one runs in all three engines, which all emulate forced colours
at the pinned Playwright (1.65.3), so it asserts that the emulation took
effect and can never pass vacuously (#3239).
"""

import pytest

from .test_tabs import ROW_TOP, chosen, open_page, tab
from .waits import same_place, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each tab's underline colour, by tab key, beside the system colours
# Highlight and Canvas as this engine computes them (read from a probe).
UNDERLINES = """() => {
  const probe = document.createElement('span');
  document.body.append(probe);
  const system = (name) => {
    probe.style.color = name;
    return getComputedStyle(probe).color;
  };
  const colours = {Highlight: system('Highlight'), Canvas: system('Canvas')};
  probe.remove();
  const tabs = Object.fromEntries([...document.querySelectorAll('[role=tab]')]
    .map((tab) => [tab.id.replace('family-tabs-tab-', ''),
                   getComputedStyle(tab).borderBottomColor]));
  return {colours, tabs};
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_forced_colours_mark_only_the_chosen_tab(page, component_origin, scheme):
    """In forced colours (Windows High Contrast) the system colours replace
    the family's text colours and accent, and would draw every tab's clear
    underline alike. Only the chosen tab keeps an underline, in Highlight;
    the others' is the background's Canvas (UI-A-006), and choosing another
    tab moves the mark without moving the row (UI-R-011)."""
    page.emulate_media(color_scheme=scheme, forced_colors="active")
    open_page(page, component_origin)
    styled(page)
    assert page.evaluate("matchMedia('(forced-colors: active)').matches")

    def marked():
        """The tabs whose underline is Highlight, after checking that every
        other tab's is Canvas."""
        found = page.evaluate(UNDERLINES)
        colours = found["colours"]
        assert colours["Highlight"] != colours["Canvas"]
        assert set(found["tabs"].values()) <= set(colours.values())
        return [
            key
            for key, colour in found["tabs"].items()
            if colour == colours["Highlight"]
        ]

    assert marked() == ["timeline"]
    before = page.evaluate(ROW_TOP)
    tab(page, "family").click()
    chosen(page, "family")
    assert marked() == ["family"]
    # Within half a pixel: Linux Firefox reports an unmoved row a
    # ten-thousandth of a pixel apart (same_place).
    assert same_place(page.evaluate(ROW_TOP), before)
