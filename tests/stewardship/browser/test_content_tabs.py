"""Pages and emails' three tabs in a browser (#1063): each opens in place, and one
that would hide an unsaved move asks first. The pages are
content_catalog_components'."""

import pytest

from .content_catalog_components import CATALOG, EMAILS, ORDER, OUTSIDE_TAB
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import eventually, has_count, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
ASKS = "Leave without saving your changes?"
FIRST_MOVABLE = "document.querySelectorAll('[data-page]')[1].dataset.page"
CHOSEN = """() => document.querySelector(
    '#content-tabs [role=tab][aria-selected=true]').dataset.tab"""


def tab(page, name):
    """One of the page's tabs."""
    return page.get_by_role("tab", name=name, exact=True)


def move(page):
    """Move the Closing page first, and do not save."""
    menu = page.get_by_role("combobox", name="Position of Closing page", exact=True)
    menu.select_option("1")
    return menu


@pytest.mark.parametrize("width", [320, 1366])
def test_each_tab_opens_in_place(page, component_origin, axe_source, width):
    """The row stays put, the address names the tab, and each tab has its list."""
    problems = open_page(page, component_origin, CATALOG, width=width)
    page.evaluate("window.notReloaded = true")
    place = tab(page, "Family form").bounding_box()
    for name, address, shown in (
        ("Outside the form", OUTSIDE_TAB, "#content-page-login_help"),
        ("Emails", EMAILS, "#email-reminder-title"),
        # A tab comes back at the address it was last shown at.
        ("Family form", "", "[data-page=closing]"),
    ):
        tab(page, name).click()
        visible(page.locator(shown))
        assert page.url == component_origin + CATALOG + address
        assert page.locator("[role=tabpanel]:not([hidden])").count() == 1
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert axe_violations(page, axe_source) == []
    assert tab(page, "Family form").bounding_box()["y"] == place["y"]
    assert page.evaluate("window.notReloaded")
    assert problems == []


def test_the_family_form_moves_when_it_was_not_the_first_tab(page, component_origin):
    """Fetched in place, its menus and its Save work as on a load."""
    problems = open_page(page, component_origin, ORDER + EMAILS, width=1366)
    tab(page, "Family form").click()
    menu = move(page)
    eventually(page, FIRST_MOVABLE + " === 'closing'")
    assert menu.input_value() == "1"
    saves = page.locator("#page-order-form").get_by_role("button", name="Save")
    assert saves.count() == 3 and saves.first.is_enabled()
    assert problems == []


def test_a_tab_asks_before_it_hides_an_unsaved_move(page, component_origin):
    """Stay keeps the move and the tab, by Back too. Leave drops the move: the
    list is then drawn as it was saved."""
    problems = open_page(page, component_origin, ORDER + EMAILS, width=1366)
    tab(page, "Family form").click()
    menu = move(page)
    dialog = page.get_by_role("dialog", name=ASKS)
    tab(page, "Outside the form").click()
    visible(dialog)
    dialog.get_by_role("button", name="Stay").click()
    hidden(dialog)
    assert page.evaluate(CHOSEN) == "form" and menu.input_value() == "1"

    page.go_back()
    visible(dialog)
    dialog.get_by_role("button", name="Stay").click()
    hidden(dialog)
    assert page.evaluate(CHOSEN) == "form" and menu.input_value() == "1"
    assert page.url == component_origin + ORDER + "?tab=form"

    tab(page, "Emails").click()
    visible(dialog)
    dialog.get_by_role("button", name="Leave without saving").click()
    visible(page.locator("#email-reminder-title"))
    assert page.url == component_origin + ORDER + EMAILS
    tab(page, "Family form").click()
    has_count(page.locator("[data-page]"), 6)
    eventually(page, FIRST_MOVABLE + " === 'people'")
    # Nothing is unsaved now, so a tab opens at once.
    tab(page, "Outside the form").click()
    visible(page.locator("#content-page-login_help"))
    assert page.locator("dialog[open]").count() == 0
    assert problems == []
