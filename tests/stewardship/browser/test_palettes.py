"""The parish's palette in a real browser (#3012).

Parish settings in each palette, light and dark, one Family page on a phone
and one page of charts draw in that palette's own colours and pass axe. The
choice moves nothing, and its previews look the same whatever palette the
page is in. What the server links is in ``tests/stewardship/test_palettes.py``.
"""

import pytest

from parishkit.stewardship.web.design_tokens import PALETTES

from .palette_components import CHARTS, FAMILY, REVIEW, settings
from .review_helpers import answer_reviews
from .settings_components import PARISH
from .test_chart_scheme import PAINTS, settle
from .test_components import axe_violations
from .test_dark_scheme import rgb
from .waits import painted, visible

CHROMIUM = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
ENGINES = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
# The colour the page's own accent token comes to.
ACCENT = """() => {
    const probe = document.body.appendChild(document.createElement('i'));
    probe.style.color = 'var(--accent)';
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
}"""
# The colours of each preview's parts, by palette and scheme.
PREVIEWS = """() => Object.fromEntries(
    [...document.querySelectorAll('[data-palette] > [data-scheme]')].map((panel) => [
        panel.parentElement.dataset.palette + ' ' + panel.dataset.scheme,
        [panel, ...panel.querySelectorAll('*')].map((el) => {
            const style = getComputedStyle(el);
            return [style.color, style.backgroundColor];
        }),
    ]))"""
# Where every part of the form that has a box is on the page, to the pixel.
PLACES = """() => [...document.querySelectorAll('#settings-form *')]
    .map((el) => [el.tagName, el.getBoundingClientRect()])
    .filter(([, box]) => box.width && box.height)
    .map(([tag, box]) => [tag, ...[box.left + window.scrollX,
        box.top + window.scrollY, box.width, box.height].map(Math.round)])"""
SIDEWAYS = "document.documentElement.scrollWidth - innerWidth"


def open_page(page, origin, path, scheme="light", width=1366):
    """``path`` with the device in ``scheme``, its heading shown."""
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    visible(page.locator("main h1").first)


@CHROMIUM
@pytest.mark.parametrize("code", list(PALETTES))
def test_parish_settings_in_each_palette(page, component_origin, axe_source, code):
    """Light, then dark: the page has the palette's accent, enough contrast
    and nothing cut off at the side."""
    for scheme in ("light", "dark"):
        open_page(page, component_origin, settings(code), scheme)
        assert page.evaluate(ACCENT) == rgb(getattr(PALETTES[code], scheme)["accent"])
        assert page.get_by_role(
            "radio", name=PALETTES[code].name, exact=True
        ).is_checked()
        assert axe_violations(page, axe_source) == []
        assert page.evaluate(SIDEWAYS) <= 0


@CHROMIUM
def test_a_family_page_and_charts_in_another_palette(
    page, component_origin, axe_source
):
    """A phone in Forest green; and Purple's charts, which use its own
    colours and none of teal's."""
    for scheme in ("light", "dark"):
        open_page(page, component_origin, FAMILY, scheme, width=390)
        expected = getattr(PALETTES["green"], scheme)["accent"]
        assert page.evaluate(ACCENT) == rgb(expected)
        assert axe_violations(page, axe_source) == []
        assert page.evaluate(SIDEWAYS) <= 0
    open_page(page, component_origin, CHARTS)
    settle(page)
    paints = {paint.lower() for paint in page.evaluate(PAINTS)["paints"]}
    purple, teal = (set(PALETTES[code].light.values()) for code in ("purple", "teal"))
    assert paints & (purple - teal)
    assert not paints & (teal - purple)


@ENGINES
def test_choosing_moves_nothing_and_previews_keep_their_colours(page, component_origin):
    """The six previews differ, and are the same on a page in teal and in
    burgundy; choosing by pointer or arrow key moves no part of the form, and
    Save opens the usual review."""
    open_page(page, component_origin, settings("burgundy"))
    previews = page.evaluate(PREVIEWS)
    open_page(page, component_origin, settings("teal"))
    assert page.evaluate(PREVIEWS) == previews
    assert len(previews) == 12
    assert len({str(colours) for colours in previews.values()}) == 12

    answer_reviews(page, component_origin, REVIEW, address=PARISH)
    places = page.evaluate(PLACES)
    page.get_by_role("radio", name="Bronze brown", exact=True).click()
    painted(page)
    assert page.evaluate(PLACES) == places
    page.keyboard.press("ArrowUp")
    painted(page)
    assert page.get_by_role("radio", name="Purple", exact=True).is_checked()
    assert page.evaluate(PLACES) == places
    page.get_by_role("button", name="Save", exact=True).click()
    dialog = page.get_by_role("dialog", name="Save the Parish settings?")
    visible(dialog)
    assert "Purple" in dialog.locator("#parish-review-summary").inner_text()


@ENGINES
def test_the_choice_fits_a_phone(page, component_origin):
    """At 320 px the previews wrap; nothing scrolls sideways."""
    open_page(page, component_origin, settings("green"), width=320)
    visible(page.locator("[data-palette=brown]"))
    assert page.evaluate(SIDEWAYS) <= 0
