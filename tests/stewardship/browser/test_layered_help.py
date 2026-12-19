"""Layered help on Admin pages (#227): the data and cautions come first.

A page's longer help is its help topic, opened by its Help control (#3196).
These tests hold that a page's cautions and data lines stay visible, that
a locked value's reason is one click away, and the page-level rules that go
with them (a laptop screen's first row, the scrollbar gutter).
"""

import pytest

from .setup_check_components import keep_start_manual
from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


# Converted Admin pages with a data table, rendered with the Admin chrome
# (sidebar, breadcrumbs, the Testing banner and the delivery warning) by the
# component fixtures. Report pages whose filters and export are collapsed
# are checked in test_filter_panel.py, measured from their heading.
LAPTOP_PAGES = ["/background", "/deliveries", "/delivery-refusals", "/presence"]
# A typical laptop browser viewport: a 1366x768 screen less the browser's
# own toolbars. Fonts differ between platforms (Linux CI's are wider), so the
# check asks only that the first row's top edge, with some room, is on screen.
LAPTOP_VIEWPORT = {"width": 1366, "height": 650}


@pytest.mark.parametrize("path", LAPTOP_PAGES)
def test_page_data_starts_on_a_laptop_screen(page, component_origin, path):
    """A converted page's first table row starts on a laptop screen."""
    page.set_viewport_size(LAPTOP_VIEWPORT)
    page.goto(component_origin + path)
    page.evaluate("document.fonts.ready.then(() => true)")
    box = page.locator("main table tbody tr").first.bounding_box()
    assert box is not None
    assert box["y"] + 40 <= LAPTOP_VIEWPORT["height"], (path, box)


# Pages converted in #227 (campaign email and schedules in help-ux-1; keys,
# refreshes and refusals in help-ux-2; the setup wizard in help-ux-3; the
# setup overview, parish data load, Pause and resume mail and Go-live
# readiness later), each with the caution or data line that must stay
# visible.
CONVERTED_PAGES = {
    "/campaign-mail": "goes to one parish address, the Testing recipient",
    "/live-family-tests-later": "never to the Family",
    "/presence": "Families with the Family form open",
    "/source-refresh": "Refresh now",
    "/backup-key": "Never give this server the private key.",
    "/delivery-refusal": "Clearing removes only this refusal",
    "/setup-parish": "Do not enter API tokens",
    "/setup-confirmation": "only this sign-in can continue or cancel setup",
    "/setup-mail-test": "The test goes only to the designated Testing recipient",
    "/setup-branding": "This logo is private",
    "/setup-source": "Check that ParishSoft answers for",
    "/setup-credential": "never shown again",
    "/setup": "Cancel permanently ends this attempt",
    "/delivery-pause": "Current live-mail inventory",
    "/go-live": "The campaign becomes active at once",
}


@pytest.mark.parametrize("path", sorted(CONVERTED_PAGES))
def test_converted_page_keeps_its_caution_visible(page, component_origin, path):
    """The page's caution or data line stays visible; its longer help is
    its help topic (#3196)."""
    # Check parish data starts its check on arrival (#2271), which replaces
    # the line this test looks for; serve it waiting for a press instead.
    keep_start_manual(page)
    page.goto(component_origin + path)
    visible(page.locator("main").get_by_text(CONVERTED_PAGES[path]).first)


def test_locked_campaign_dates_are_one_line_with_a_tip(page, component_origin):
    """Locked dates show one line; why they lock opens from its "i" tip (#227)."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(component_origin + "/schedule-settings-locked")
    line = page.locator("#window-locked")
    visible(line)
    assert line.bounding_box()["height"] < 40
    bubble = page.locator("#window-locked-tip")
    expect(bubble).to_be_hidden()
    page.locator('button[aria-controls="window-locked-tip"]').click()
    visible(bubble)
    expect(bubble).to_contain_text("lock once the campaign goes live")


@pytest.mark.parametrize("path", ["/setup-credential", "/background", "/family-login"])
def test_theme_reserves_the_scrollbar_gutter(page, component_origin, path):
    """Both portals reserve the scrollbar's space on every page (#607)."""
    page.goto(component_origin + path)
    gutter = page.evaluate("getComputedStyle(document.documentElement).scrollbarGutter")
    assert gutter == "stable", (path, gutter)
