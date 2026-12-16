"""The Family form in the device's light and dark schemes (#2754, F5 of #2582).

The Family pages follow the device's scheme with no switch (the Stewardship
UI spec, "Colour scheme of Family pages"). With the device asking for each
scheme, at a 320 px phone and a 1366 px laptop, every form page, Review and
the thank-you page draw from that scheme's family tokens and pass axe's WCAG
2.2 AA rules (UI-A-002), contrast included. Walking them loads no stylesheet
or script beyond those the server's page links, so
``test_family_page_weight.py``, which weighs those, counts everything the
form loads. The pages
without the form are checked in both schemes by ``test_family_shell.py``.
"""

import pytest

from ..test_family_page_weight import PAGES, assets
from .test_components import axe_violations
from .test_dark_scheme import family_colours, family_colours_of, family_leftovers
from .test_family_pages import paged_form
from .test_family_remaining_pages import at_end
from .test_family_response import answer_cards, current_page, expect, prepare

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The path of every stylesheet and script the page has fetched so far.
FETCHED = """() => performance.getEntriesByType("resource")
  .map((entry) => new URL(entry.name).pathname)
  .filter((path) => /\\.(css|js)$/.test(path))"""


def linked():
    """The stylesheets and scripts the server's Family form links, as the
    weight test reads them: one the script adds later is not among them."""
    return {"/static/" + path for path in assets(PAGES["family.html"]())}


def checked(page, axe_source, scheme, where):
    """Assert the shown page draws from ``scheme`` and passes axe there.

    In dark, no visible element keeps a light surface or light text. The
    page is scrolled to its end first, so the sticky row covers no control
    (as ``test_family_remaining_pages.at_end`` explains).
    """
    at_end(page)
    assert family_colours(page) == family_colours_of(scheme), where
    if scheme == "dark":
        assert family_leftovers(page) == [], where
    assert axe_violations(page, axe_source) == [], where


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_every_form_page_follows_the_device_and_passes_axe(
    page, component_origin, axe_source, width, scheme
):
    """Each page, Review and Thank you in the device's scheme, axe-clean;
    no stylesheet or script beyond those linked; no script error."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 900})
    prepare(
        page,
        component_origin,
        form=paged_form(),
        submit=lambda route: route.fulfill(json={"accepted": True}),
    )
    links = page.locator("[data-step-link]")
    expect(links.first).to_be_attached()
    for _ in range(links.count()):
        checked(page, axe_source, scheme, current_page(page))
        if current_page(page) == "financial":
            # The annual pledge is required; zero is a valid answer.
            page.get_by_label("Annual pledge in dollars").fill("0")
        answer_cards(page)
        # The last page's Next is the form's submit, which opens Review.
        page.get_by_role("button", name="Next", exact=True).click()
    submit = page.get_by_role("button", name="Submit to Sample Parish")
    expect(submit).to_be_visible()
    checked(page, axe_source, scheme, "review")
    submit.click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    checked(page, axe_source, scheme, "thank you")
    assert set(page.evaluate(FETCHED)) <= linked()
    assert errors == []
