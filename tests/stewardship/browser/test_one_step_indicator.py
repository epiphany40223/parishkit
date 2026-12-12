"""A page shows one numbered step indicator (#2976).

Stewardship UI conventions, "One step indicator": a page inside the Campaign
setup wizard shows the wizard's stepper and never the change flow's Make
changes, Review, Apply as well; the same page outside the wizard keeps the
flow's steps. ``admin-flow-steps.html`` makes the choice, so these checks
draw the real templates with the change flow placed as each real view
places it (``stepper_components.CHANGE_FLOW``) and count what the browser
shows.
"""

import pytest

from . import artwork_components as artwork
from . import campaign_create_components as create
from . import campaign_settings_components as settings
from . import stepper_components as stepper
from .test_admin_notices import open_page

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Every numbered step indicator the page draws, and how many of each it
# shows: a stepper (the Campaign setup stepper, the setup wizard's, or Go
# live's step bar, all nav.setup-stepper) and a flow's steps.
INDICATORS = """() => {
  const all = [...document.querySelectorAll('nav.setup-stepper, .flow-steps')];
  const shown = all.filter((el) => el.checkVisibility());
  return {
    drawn: all.length,
    stepper: shown.filter((el) => el.matches('nav.setup-stepper')).length,
    campaign: shown.filter((el) => el.id === 'campaign-stepper').length,
    flow: shown.filter((el) => el.matches('.flow-steps')).length,
  };
}"""

# Inside the wizard: the Campaign setup stepper alone.
WIZARD = {"drawn": 1, "stepper": 1, "campaign": 1, "flow": 0}
# Outside it: the flow's steps alone.
OUTSIDE = {"drawn": 1, "stepper": 0, "campaign": 0, "flow": 1}

# Each page whose view places the change flow, inside the wizard and, where
# the page has one, the same page outside it (Create the campaign is only
# ever inside it; its applied status is outside it).
PAIRS = [
    (stepper.DIRECT_SETTINGS, stepper.SETTINGS_OUTSIDE),
    (stepper.PATH, stepper.SHARE_OUTSIDE),
    (stepper.DIRECT, stepper.SHARE_OUTSIDE),
    (stepper.EDITOR, stepper.EDITOR_OUTSIDE),
    (stepper.EDITOR_DIRECT, stepper.EDITOR_OUTSIDE),
    (stepper.NEW_DIRECT, stepper.NEW_OUTSIDE),
    (stepper.EDIT_DIRECT, stepper.NEW_OUTSIDE),
    (stepper.DATES_STEP, stepper.DATES_OUTSIDE),
    (stepper.DATES_STEP_REFUSED, stepper.DATES_OUTSIDE),
    (artwork.STEP, artwork.PAGE),
    (create.PAGE, create.APPLIED),
    (stepper.DIRECT_SETTINGS, settings.DRAFT),
]


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(("inside", "outside"), PAIRS)
def test_a_flow_page_shows_the_stepper_inside_the_wizard_and_its_steps_outside(
    page, component_origin, inside, outside, width
):
    """Each page that places the change flow shows only the Campaign setup
    stepper inside the wizard, and only the flow's Make changes, Review,
    Apply outside it (#2976)."""
    open_page(page, component_origin, inside, width=width)
    assert page.evaluate(INDICATORS) == WIZARD
    open_page(page, component_origin, outside, width=width)
    assert page.evaluate(INDICATORS) == OUTSIDE


def _stepper_pages(responses):
    """Every whole page among the fixtures that draws a stepper.

    The Campaign setup stepper, the setup wizard's and Go live's step bar
    all draw ``nav.setup-stepper``; in-place answers (no ``<html``) are
    left out, since they replace part of a page that is counted whole.
    """
    return sorted(
        path
        for path, (kind, body) in responses.items()
        if kind == "text/html"
        and isinstance(body, str)
        and "<html" in body
        and 'class="setup-stepper"' in body
    )


def _hold_posts(route):
    """Refuse a page's POSTs, so a page that starts its own work when it
    loads (setup's Check parish data) stays the page being counted."""
    if route.request.method == "POST":
        route.abort()
    else:
        route.continue_()


@pytest.mark.parametrize("width", [320, 1366])
def test_every_wizard_page_shows_one_step_indicator(
    page, component_origin, component_responses, width
):
    """Every wizard page the fixtures draw shows exactly one numbered step
    indicator: its stepper, never a flow's steps beside it (#2976).

    Each page opens in a tab of its own, closed after counting, so nothing
    a page does after it loads reaches the next one.
    """
    responses, _posts = component_responses
    paths = _stepper_pages(responses)
    # The sweep must cover the Campaign setup stepper's pages, never pass
    # on an empty or shrunken list.
    assert len(paths) >= 20 and set(paths) >= {p for p, _ in PAIRS[:10]}
    wrong = {}
    for path in paths:
        tab = page.context.new_page()
        try:
            tab.set_viewport_size({"width": width, "height": 900})
            tab.route("**/*", _hold_posts)
            tab.goto(component_origin + path)
            shown = tab.evaluate(INDICATORS)
        finally:
            tab.close()
        if (shown["stepper"], shown["flow"], shown["drawn"]) != (1, 0, 1):
            wrong[path] = shown
    assert wrong == {}
