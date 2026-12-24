"""The setup wizard asks before it discards typing (#3782).

ui-conventions "Wizards" rule 6, as in the campaign wizard
(test_campaign_back_confirm.py) and with the same dialog: while the form a
step saves holds a change, Back, the step links, Setup overview and
cancellation and a blocked step's Go to that step first ask. Setup pages
have no change gate, so a change is what differs from the page as drawn, a
chosen logo, or a form that a refused save drew again. Each page is drawn
from the real templates.
"""

import pytest

from .setup_order_components import FINISH_READY
from .test_campaign_back_confirm import TITLE, stand_in
from .test_components import axe_violations
from .test_setup_logo_preview import real_png
from .waits import focused, has_value, hidden, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

BACK = ".setup-actions a.setup-back"
OVERVIEW = ".setup-overview-link a"
# The step bar on a phone; the open list on a wide screen.
BAR = ".setup-track a[href]:not([aria-current])"
LIST = ".setup-stepper-wide a[href]:not([aria-current])"


def follow(page, origin, selector):
    """The link ``selector`` names, the address it leads to (answered with a
    stand-in page) and the list of POSTs the page sends."""
    link = page.locator(selector).first
    target = link.get_attribute("href")
    return link, origin + target, stand_in(page, origin, target)


@pytest.mark.parametrize(
    "path", ["/setup-parish", "/setup-access", "/setup-credential", "/setup-branding"]
)
def test_an_unchanged_step_goes_back_at_once(page, component_origin, path):
    """Nothing typed, nothing asked. The Parish step's time zone starts on
    the browser's own zone, which the reader did not type."""
    page.goto(component_origin + path)
    link, target, _ = follow(page, component_origin, BACK)
    link.click()
    page.wait_for_url(target)


@pytest.mark.parametrize(
    "width,selector",
    [(320, BACK), (320, BAR), (320, OVERVIEW), (1280, BACK), (1280, LIST)],
)
def test_typing_asks_before_every_way_out(
    page, component_origin, axe_source, width, selector
):
    """Stay keeps the typing and the focus; Discard follows the link and
    posts nothing."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": width, "height": 900})
    path = "/setup-testing"
    page.goto(component_origin + path)
    link, target, posts = follow(page, component_origin, selector)
    field = page.locator("[name=testing_recipient]")
    field.fill("tests@example.org")
    link.click()
    dialog = page.get_by_role("dialog", name=TITLE)
    visible(dialog)
    focused(dialog.get_by_role("button", name="Stay"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
    dialog.get_by_role("button", name="Stay").click()
    hidden(dialog)
    focused(link)
    has_value(field, "tests@example.org")
    assert page.url == component_origin + path
    link.click()
    dialog.get_by_role("button", name="Discard and go back").click()
    page.wait_for_url(target)
    assert posts == [] and failures == []


def type_key(page):
    """Paste a key, which is never shown again once the page is left."""
    page.locator("[name=candidate]").fill("synthetic-key")


def choose_logo(page):
    """Choose a logo and save nothing."""
    page.locator("input[name=logo]").set_input_files(real_png())


def choose_zone(page):
    """Choose another time zone than the browser's."""
    page.locator("select[name=timezone]").select_option("America/Chicago")


def change_nothing(page):
    """The page as the refused save drew it."""


@pytest.mark.parametrize(
    "path,change",
    [
        ("/setup-credential", type_key),
        ("/setup-branding", choose_logo),
        ("/setup-parish", choose_zone),
        ("/setup-parish-invalid", change_nothing),
    ],
)
def test_each_kind_of_change_asks(page, component_origin, path, change):
    """A pasted key, a chosen logo and a chosen zone count; so does what a
    refused save drew again, which was typed and never saved."""
    page.goto(component_origin + path)
    link, _, _ = follow(page, component_origin, BACK)
    change(page)
    link.click()
    visible(page.get_by_role("dialog", name=TITLE))
    assert page.url == component_origin + path


def test_a_blocked_steps_own_link_asks(page, component_origin):
    """Go to that step, on a credential step an earlier one blocks, would
    drop a pasted key like any other way out; with none it leaves at once."""
    page.goto(component_origin + "/setup-credential-blocked")
    link, target, posts = follow(
        page, component_origin, "#credential-prerequisite a[href]"
    )
    type_key(page)
    link.click()
    dialog = page.get_by_role("dialog", name=TITLE)
    visible(dialog)
    dialog.get_by_role("button", name="Stay").click()
    hidden(dialog)
    focused(link)
    has_value(page.locator("[name=candidate]"), "synthetic-key")
    page.locator("[name=candidate]").fill("")
    link.click()
    page.wait_for_url(target)
    assert posts == []


def test_saving_never_asks(page, component_origin):
    """Save and continue posts what was typed, with no question. The 204
    keeps the page, as in test_form_submission.py."""
    sent = []

    def keep_the_page(route):
        """Note the save and leave the page as it is; let the page through."""
        if route.request.method == "POST":
            sent.append(route.request)
            route.fulfill(status=204)
        else:
            route.fallback()

    page.route(component_origin + "/setup-testing", keep_the_page)
    page.goto(component_origin + "/setup-testing")
    page.locator("[name=testing_recipient]").fill("tests@example.org")
    page.get_by_role("button", name="Save and continue").click()
    recorded(page, sent, 1)
    assert page.locator("dialog[open]").count() == 0


def test_undone_typing_asks_nothing(page, component_origin):
    """A change typed and then undone is no change."""
    page.goto(component_origin + "/setup-testing")
    link, target, _ = follow(page, component_origin, BACK)
    field = page.locator("[name=testing_recipient]")
    drawn = field.input_value()
    field.fill("tests@example.org")
    field.fill(drawn)
    link.click()
    page.wait_for_url(target)


def test_finish_setups_box_asks_nothing(page, component_origin):
    """Finish setup's confirmation box saves nothing, so nothing is lost."""
    page.goto(component_origin + FINISH_READY)
    link, target, _ = follow(page, component_origin, BACK)
    page.locator("input[name=confirmed]").check()
    link.click()
    page.wait_for_url(target)
