"""Admin refusals at their levels, drawn alike on every page (#3100).

Each Admin error page draws its refusal as one family notice at the level
its status gives it (UI-R-025; UI-R-022): an outage a warning with
role="status", anything else an error
with role="alert". On a classic page classic-bridge.css draws that notice
as a converted page does (its rule 5), and so it draws a ParishSoft
refresh's failed, late and held notices on Integration settings. Here, at
320 and 1366 px, light and dark:
each notice is at its level, with the level's icon in a column of its own
beside the words, nothing passes the window, and axe finds nothing; and a
classic page's notice has the same look as a converted page's at the same
level. Which level each status gets is test_refusal_levels.py's.
"""

import pytest

from .refusal_components import (
    INTEGRATION,
    INTEGRATION_HELD,
    INTEGRATION_LATE,
    PAGES,
    REFRESH_HELD,
)
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

ROLES = {"warning": "status", "danger": "alert"}
ICONS = {"warning": "i-warning", "danger": "i-error"}
# The one refusal notice in the page's main region: its classes, role and
# icon, whether the icon stands beside the words (left of them and level
# with their first line), and the look a level gives it.
NOTICE = """(selector) => {
  const notices = [...document.querySelectorAll(selector)]
    .filter((n) => n.checkVisibility());
  // Not one: name each notice found, so a failure says which they were.
  const named = (n) => n.className + ': '
    + n.textContent.trim().replace(/\\s+/g, ' ').slice(0, 80);
  if (notices.length !== 1) {
    return {count: notices.length, found: notices.map(named)};
  }
  const notice = notices[0];
  const icon = notice.querySelector(':scope > svg.icon');
  const body = notice.querySelector(':scope > .notice-body');
  const box = (el) => el.getBoundingClientRect();
  const style = getComputedStyle(notice);
  const mark = getComputedStyle(icon);
  return {
    count: 1,
    classes: notice.className,
    role: notice.getAttribute('role'),
    icon: icon.querySelector('use').getAttribute('href').split('#')[1],
    beside: box(icon).right <= box(body).left
      && box(icon).top < box(body).bottom && box(body).top < box(icon).bottom,
    look: {
      background: style.backgroundColor,
      border: [style.borderTopColor, style.borderTopWidth,
        style.borderInlineStartWidth, style.borderTopLeftRadius],
      padding: [style.paddingTop, style.paddingInlineStart],
      font: style.fontSize,
      icon: [mark.color, mark.width, mark.height],
      offset: Math.round(box(icon).top - box(notice).top),
      gap: Math.round(box(body).left - box(icon).right),
    },
  };
}"""


def read(page, selector):
    """The page's one notice under ``selector``, as NOTICE reads it."""
    found = page.evaluate(NOTICE, selector)
    assert found["count"] == 1, found
    return found


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_each_refusal_is_one_notice_at_its_level(
    page, component_origin, axe_source, path, width, scheme
):
    """Its level's class, role and icon, the icon beside the words, nothing
    past the window and no axe violation."""
    heading, level, _classic = PAGES[path]
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.locator("main h1").inner_text().strip() == heading
    notice = read(page, "main .notice:not(dialog *)")
    assert notice["classes"].split()[:2] == ["notice", f"notice-{level}"]
    assert (notice["role"], notice["icon"]) == (ROLES[level], ICONS[level])
    assert notice["beside"], notice
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(
    ("classic", "converted"),
    [
        ("/refusal-census-503", "/refusal-financial-503"),
        ("/refusal-census-400", "/refusal-financial-400"),
        ("/refusal-admin-503", "/refusal-financial-503"),
        ("/refusal-availability-maintenance", "/refusal-financial-503"),
        ("/refusal-setup-unavailable", "/refusal-financial-503"),
    ],
)
def test_a_classic_pages_refusal_looks_as_a_converted_pages(
    page, component_origin, classic, converted, scheme
):
    """The bridge draws the family notice in a classic body: the same
    colours, line, corners, room, type and icon as on a converted page."""
    looks = []
    for path in (classic, converted):
        open_page(page, component_origin, path, width=1366, scheme=scheme)
        styled(page)
        looks.append(read(page, "main .notice:not(dialog *)")["look"])
    assert PAGES[classic][2] and not PAGES[converted][2]
    assert looks[0] == looks[1]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_a_failed_reload_is_the_error_notice_on_the_converted_settings_page(
    page, component_origin, axe_source, width, scheme
):
    """Integration settings' failed reload: the danger notice with the error
    icon beside its words and its Run a full refresh now button inside it,
    now that Integration settings is converted (A8 slice 5),
    with the same look as another converted page's danger notice."""
    problems = open_page(
        page, component_origin, INTEGRATION, width=width, scheme=scheme
    )
    styled(page)
    # Not a dialog's refusal line, the same notice, empty and hidden (#3198).
    reload_notice = "main .notice-danger:not([data-confirm-error])"
    notice = read(page, reload_notice)
    assert (notice["role"], notice["icon"]) == ("status", "i-error")
    assert notice["beside"], notice
    failed = page.locator(reload_notice)
    assert "did not finish" in failed.inner_text()
    button = failed.get_by_role("button", name="Run a full refresh now")
    inside = failed.bounding_box()
    shown = button.bounding_box()
    assert inside["x"] <= shown["x"] and shown["x"] + shown["width"] <= (
        inside["x"] + inside["width"] + 0.5
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []
    assert problems == []
    if width == 1366:
        open_page(
            page, component_origin, "/refusal-financial-400", width=width, scheme=scheme
        )
        styled(page)
        assert read(page, "main .notice:not(dialog *)")["look"] == notice["look"]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_a_late_refresh_is_the_warning_notice_on_the_converted_settings_page(
    page, component_origin, axe_source, width, scheme
):
    """Integration settings' late full refresh: the warning notice with the
    warning icon beside its words and its Run a full refresh now button
    inside it, now that Integration settings is converted (A8 slice 5)."""
    problems = open_page(
        page, component_origin, INTEGRATION_LATE, width=width, scheme=scheme
    )
    styled(page)
    # The signed-in page's Testing mode banner is a warning notice too, in
    # the page-wide notices (data-admin-chrome) at the top of main, so read
    # the page's own warning: the refresh block's, outside that region.
    own = "main .notice-warning:not([data-admin-chrome], [data-admin-chrome] *)"
    notice = read(page, own)
    assert notice["classes"].split()[:2] == ["notice", "notice-warning"]
    assert (notice["role"], notice["icon"]) == ("status", "i-warning")
    assert notice["beside"], notice
    late = page.locator(own)
    assert "is 120 minutes late." in late.inner_text()
    visible(late.get_by_role("button", name="Run a full refresh now"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []
    assert problems == []
    if width == 1366:
        open_page(
            page, component_origin, "/refusal-financial-503", width=width, scheme=scheme
        )
        styled(page)
        assert read(page, "main .notice:not(dialog *)")["look"] == notice["look"]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_a_held_refresh_is_the_information_notice_on_both_kinds_of_page(
    page, component_origin, axe_source, width, scheme
):
    """A full refresh held during a Family send is the information notice
    with the information icon beside its words, on Integration settings
    in the same look as on Refresh from ParishSoft (both converted since
    A8 slice 5)."""
    looks = []
    for path, selector in (
        (INTEGRATION_HELD, "main .notice-info"),
        (REFRESH_HELD, "main .notice-info"),
    ):
        problems = open_page(page, component_origin, path, width=width, scheme=scheme)
        styled(page)
        notice = read(page, selector)
        assert notice["classes"].split()[:2] == ["notice", "notice-info"]
        assert (notice["role"], notice["icon"]) == ("status", "i-info")
        assert notice["beside"], notice
        assert "is held while Family emails are being sent" in (
            page.locator("main .notice-info").inner_text()
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert axe_violations(page, axe_source) == []
        assert problems == []
        looks.append(notice["look"])
    assert looks[0] == looks[1]
