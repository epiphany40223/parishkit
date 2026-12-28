"""The Updates page (#3214): every state fits, and its status re-reads itself
without moving anything (UI-R-011, UI-R-012)."""

import re

import pytest

from .test_admin_notices import open_page
from .test_components import axe_violations
from .updates_components import NOW, PAGE, STATES, STATUS, UNREADY
from .waits import has_text, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  return {
    sideways: document.documentElement.scrollWidth > innerWidth,
    past: [...document.querySelectorAll('.updates-page *')]
      .filter((el) => el.checkVisibility() && !el.closest('.visually-hidden'))
      .filter((el) => el.getBoundingClientRect().right > column.right + 0.5).length,
  };
}"""
# Where the status's last fact, and so whatever is below it, ends.
FOOT = "document.getElementById('updates-now').getBoundingClientRect().bottom"


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_every_state_fits_in_the_same_room_and_passes_axe(
    page, component_origin, axe_source, width, scheme
):
    """The states take each other's place as the page polls, so all are as tall."""
    feet = {}
    for name in [*STATES, *(name for name in UNREADY if name not in STATES)]:
        problems = open_page(
            page, component_origin, PAGE + name, width=width, scheme=scheme
        )
        styled(page)
        assert page.evaluate(LAYOUT) == {"sideways": False, "past": 0}, name
        assert axe_violations(page, axe_source) == [], name
        assert problems == [], name
        feet[name] = round(page.evaluate(FOOT))
    assert len(set(feet.values())) == 1, feet


def test_settings_that_cannot_be_used_say_who_puts_them_right(page, component_origin):
    """#4058: first what an Administrator can do in the form below, if there is one
    that helps, and only then the IT person's part."""
    save = "Save good settings below. Ask IT: If this comes back"
    for name, words, form in (
        ("barred", save, True),
        ("gone", save, True),
        ("copy", save, True),
        ("barred-unready", "Ask IT: Follow “The update policy”", False),
        ("newer", "Ask IT: A newer version saved them", False),
        ("refused", "Ask IT: The update log on the server says why", True),
    ):
        open_page(page, component_origin, PAGE + name, width=1366)
        has_text(page.locator(".updates-note"), re.compile(re.escape(words)))
        assert (page.locator("#updates-form").count() == 1) == form, name


@pytest.mark.parametrize("width", [320, 700, 1024, 1366])
def test_a_new_version_moves_nothing(page, component_origin, width):
    """Its row is there without one, with room for its words (UI-R-011)."""
    heights = set()
    for name, words in (
        ("on", "none to show"),
        ("ready", "1.62.0 is ready to install (found "),
        ("found", "1.62.0 (found "),
    ):
        open_page(page, component_origin, PAGE + name, width=width)
        styled(page)
        row = page.locator(".updates-new")
        has_text(row.locator("dd"), re.compile("^" + re.escape(words)))
        heights.add(round(row.bounding_box()["height"]))
    assert len(heights) == 1, heights


def test_the_status_reads_itself_again_and_moves_nothing(page, component_origin):
    """Every 30 seconds, from its own address, and passively."""
    page.clock.install(time=NOW)
    reads = []
    page.on(
        "request",
        lambda r: (
            r.url.endswith(STATUS) and reads.append(r.headers.get("x-parishkit-read"))
        ),
    )
    open_page(page, component_origin, PAGE + "waiting-unready", width=1366)
    styled(page)
    note = page.locator(".updates-note")
    has_text(note, re.compile("looks every 15 minutes"))
    foot = page.evaluate(FOOT)
    page.clock.run_for(31_000)
    has_text(note, re.compile("An update did not finish"))
    has_text(
        page.locator("[data-live-announcer]"), re.compile("An update did not finish")
    )
    assert page.evaluate(FOOT) == foot and len(reads) == 1
    # The settings came with it, so the two never disagree.
    has_text(page.locator("#updates-settings dt").first, "Check for new releases")


def test_the_readers_own_hours_show_only_in_another_zone(page, component_origin):
    """Beside the hours of the zone they were saved in, in the same clock."""
    beside = "2:00 AM and 5:00 AM, America/New_York"
    for zone, own in (
        ("America/New_York", ""),
        ("America/Los_Angeles", " (11:00 PM to 2:00 AM your time)"),
    ):
        context = page.context.browser.new_context(timezone_id=zone)
        try:
            other = context.new_page()
            open_page(other, component_origin, PAGE + "on-unready", width=1366)
            row = other.locator("#updates-settings dd").nth(3)
            has_text(row, beside + own)
        finally:
            context.close()
