"""The Admin error and availability pages on the converted base (#3076,
part 2).

The Admin halves of ``error.html`` and ``availability.html`` are laid out
as the sign-in pages are (``stewardship-sign-in.css``), on ``.error-page``
content, which an Export button still reads as its reason
(``test_export_in_place.py``): without the menu (no one signed in,
before setup, or the outage fallback), one centred card on the subtle
surface with a full-width button, and the parish's logo and name at its
top once setup has saved a parish; with the menu, the ordinary page
column. Each state loads
no ui-v1.css, fits 1366 and 320 px with no sideways page scroll (the UI
conventions' "Product facts"), passes axe in light and dark (UI-A-002),
and shows its refusal as one notice at its status's level with its icon
beside its words (UI-R-025, UI-R-022), and offers one primary button and
at most one other (UI-R-020, #3417). Without JavaScript only the Admin
portal's panel shows (UI-R-001), as on every Admin page. What each page
says, and which page each way on opens, is checked where it was before:
``test_web_error_pages.py``, ``test_admin_ended_sign_in.py`` and
``test_refusal_levels.py``; the Family halves are
``test_admin_javascript_gate.py``'s.
"""

import pytest

from . import admin_error_components as pages
from .keyboard import tab_to_next
from .test_admin_javascript_gate import _assert_only_panel
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_sign_in_pages import BRAND
from .test_sign_in_pages import LAYOUT as SIGN_IN_LAYOUT
from .waits import eventually, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The sign-in pages' layout read, on these pages' content (.error-page).
LAYOUT = SIGN_IN_LAYOUT.replace(".sign-in-page", ".error-page")
WARNING, DANGER = ("warning", "i-warning"), ("danger", "i-error")
# Each state's one notice: an outage (503) is the warning, anything else
# the error (test_refusal_levels.py).
NOTICES = {
    pages.NOT_FOUND: DANGER,
    pages.NOT_FOUND_BRANDED: DANGER,
    pages.UNAVAILABLE: WARNING,
    pages.BAD_LINK: DANGER,
    pages.INVALID: DANGER,
    pages.SIGNED_OUT: DANGER,
    pages.OUTAGE: WARNING,
    pages.LOCAL: WARNING,
    pages.FORM_OLD: DANGER,
    pages.FORM_OLD_CARD: DANGER,
    pages.FORM_NO_COOKIE: DANGER,
    pages.FORM_REFUSED: DANGER,
    pages.NO_ACCESS: DANGER,
    pages.GONE: DANGER,
    pages.NOT_AVAILABLE: DANGER,
    pages.MANY: DANGER,
    pages.SETUP: WARNING,
    pages.RESTORING_SIGNED_IN: WARNING,
    pages.REVIEW_FIRST: WARNING,
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(pages.HEADINGS))
def test_each_state_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit and UI-A-002 on the converted base: no classic sheet,
    nothing past the page column, room around a button's words, no axe
    violation, the base's heading, the notice at its level with its icon
    beside its words, and the card exactly when there is no menu."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.evaluate(LAYOUT) == {
        "classic": False,
        "sideways": False,
        "past": [],
        "cramped": [],
        "heading": pages.HEADINGS[path],
        "notices": [list(NOTICES[path])],
        "menu": path in pages.SIGNED_IN,
        "card": path not in pages.SIGNED_IN,
    }
    assert axe_violations(page, axe_source) == []
    assert problems == []


BACK, HOME = "Return to the previous page", "Go to Home"
# Each state's buttons in order: the primary's words, then the secondary's
# (#3417). Without the menu, the other way there, Home is always one of them.
# The portal's unavailable page has no next step, so no primary, except for
# an Administrator during a restore review (#3961).
WAYS = {
    pages.NOT_FOUND: (HOME, None),
    pages.NOT_FOUND_BRANDED: (HOME, None),
    pages.UNAVAILABLE: (HOME, None),
    pages.BAD_LINK: (HOME, None),
    pages.INVALID: (BACK, HOME),
    pages.SIGNED_OUT: ("Sign in", None),
    pages.OUTAGE: (BACK, HOME),
    pages.LOCAL: (BACK, HOME),
    pages.FORM_OLD: (BACK, None),
    pages.FORM_OLD_CARD: (BACK, HOME),
    pages.FORM_NO_COOKIE: (BACK, HOME),
    pages.FORM_REFUSED: (HOME, None),
    pages.NO_ACCESS: (HOME, None),
    pages.GONE: (BACK, None),
    pages.NOT_AVAILABLE: (BACK, "Go to Campaign settings"),
    pages.MANY: (BACK, None),
    pages.SETUP: (None, "Sign out"),
    pages.RESTORING_SIGNED_IN: (None, "Sign out"),
    pages.REVIEW_FIRST: ("Go to Restore review", "Sign out"),
}
# The page's own controls (every visible link and button of its content) and
# its notice's list items.
CONTROLS = """() => ({
  controls: [...document.querySelectorAll('.error-page :is(a, button)')]
    .filter((el) => el.checkVisibility())
    .map((el) => {
      const box = el.getBoundingClientRect();
      return {
        words: el.textContent.trim(),
        primary: el.matches('.btn-primary'),
        fill: getComputedStyle(el).backgroundColor,
        small: Math.min(box.width, box.height) < 24,
      };
    }),
  items: document.querySelectorAll('.error-page .notice li').length,
})"""


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(pages.HEADINGS))
def test_one_primary_button_and_no_one_item_list(page, component_origin, path, width):
    """#3417: at most one primary (UI-R-020), drawn unlike the secondary, and
    at most one other control, each a target of 24 px or more (UI-A-004); a
    single sentence is never a one-item list."""
    open_page(page, component_origin, path, width=width)
    styled(page)
    found = page.evaluate(CONTROLS)
    controls = found["controls"]
    expected = [
        (words, kind == 0) for kind, words in enumerate(WAYS[path]) if words is not None
    ]
    assert [(c["words"], c["primary"]) for c in controls] == expected
    assert [c["words"] for c in controls if c["small"]] == []
    assert len({c["fill"] for c in controls}) == len(controls)
    assert found["items"] == (2 if path == pages.MANY else 0)


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    "path",
    [pages.FORM_OLD, pages.FORM_OLD_CARD, pages.FORM_NO_COOKIE, pages.FORM_REFUSED],
)
def test_a_refused_forms_way_on_works_by_keyboard(page, component_origin, path, width):
    """#3456: past the skip link, Tab reaches the page's first button, whose
    focus shows, and Enter follows it."""
    from playwright.sync_api import expect

    open_page(page, component_origin, path, width=width)
    styled(page)
    button = page.locator(".error-page a.btn-primary")
    address = button.get_attribute("href")
    page.locator("#main").focus()
    tab_to_next(page)
    while not page.evaluate("document.activeElement.closest('.error-page')"):
        assert page.evaluate("document.activeElement !== document.body")
        tab_to_next(page)
    expect(button).to_be_focused()
    assert button.evaluate("(el) => getComputedStyle(el).outlineStyle") != "none"
    page.keyboard.press("Enter")
    page.wait_for_url(component_origin + address)


@pytest.mark.parametrize("path", [pages.SIGNED_OUT, pages.OUTAGE, pages.SETUP])
def test_without_javascript_only_the_panel_shows(
    browser_engine, component_origin, path
):
    """UI-R-001 on the converted base: with script off, an Admin error or
    availability page shows the panel, and nothing can be used."""
    context = browser_engine.new_context(java_script_enabled=False)
    try:
        page = context.new_page()
        page.goto(component_origin + path)
        _assert_only_panel(page)
    finally:
        context.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_signed_out_card_names_the_parish(page, component_origin, width, scheme):
    """Signed out, once setup has saved a parish, the error page's card
    starts with the parish's logo and name, centred above the heading, as
    the sign-in card does (#3153); the logo at its reserved size."""
    open_page(
        page, component_origin, pages.NOT_FOUND_BRANDED, width=width, scheme=scheme
    )
    styled(page)
    # Wait for the file, so the drawn size is the logo's own.
    eventually(page, "document.querySelector('main .brand img').naturalWidth > 0")
    found = page.evaluate(BRAND)
    assert found["words"] == "Saint Example Parish"
    assert found["above"] and found["first"] and found["centred"]
    assert found["reserved"] == found["logo"]
