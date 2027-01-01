"""Sync's notices on its real pages: the family's layout (#2643).

The family layer draws every notice as a grid (UI conventions, "Family
components", Notices): the icon in a column of its own beside the text at
every width, 320 px included with a classic scrollbar's room reserved
(#2420 decision 2); below 40rem the action under the text, lined up with
it; from 40rem the action at the notice's end. Sync's module and Settings
pages once re-wrapped their notices themselves (config-form.css,
settings.css); this runs the family's own check
(``shared_ui.components.notice_problems``) on each of their notice states,
with and without an action, at each width and in both schemes.
"""

import pytest
from shared_ui.components import notice_layouts, notice_problems

from . import test_modules_browser as modules
from . import test_settings_browser as settings_page
from .conftest import ENGINES, visit

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("fake_module"),
]

# 320 px less a classic scrollbar's 16 px (Linux keeps that room), 320 px,
# a tablet with the drawer, and a laptop with the sidebar.
WIDTHS = (304, 320, 700, 1440)
SCHEMES = ("light", "dark")


def damaged(page):
    """The module page with its stored config damaged: a notice whose
    action is a button (Reset to defaults)."""
    modules.damaged_config()
    page.reload()


# Each state: its page, what shows its notice, and whether that notice has
# an action.
STATES = {
    # A link action with an icon (opens a new tab), in .cf-main.
    "module-out-of-date": (modules.MODULE, modules.show_stale, True),
    # A button action, in .cf-main.
    "module-damaged": (modules.MODULE, damaged, True),
    # No action: the error summary's list.
    "module-refused": (modules.MODULE, modules.show_refused, False),
    # A link action with an icon, in .settings.
    "settings-out-of-date": (settings_page.PARISH, settings_page.show_stale, True),
    # No action.
    "settings-refused": (settings_page.SIGN_IN, settings_page.show_refused, False),
}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(STATES))
def test_each_notice_keeps_the_familys_layout(
    browser_engine, app, state, width, scheme
):
    """The icon beside the text, the action under it (narrow) or at its end
    (wide), nothing past the notice's padding, no sideways scroll from
    320 px."""
    app.configure_provider()
    settings_page.other(bound=True)
    url, show, with_action = STATES[state]
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(url))
        show(page)
        notices = notice_layouts(page)
        assert notices, state
        assert any(notice["action"] for notice in notices) == with_action
        assert notice_problems(page) == []
        # UI-A-002's narrowest page is 320 px; 304 px only stands in for
        # its classic scrollbar, for the notices.
        assert width < 320 or page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
    finally:
        context.close()
