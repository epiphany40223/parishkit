"""Hosted files, Parish settings and Parish logos on the converted base (#3072).

A6 of #2420: Hosted files, Change placeholder name, Parish settings and
Parish logos stand on admin-page.html in the family look. Each state here
loads no ui-v1.css and draws no classic body, fits 1366 and 320 px with no
sideways page scroll and nothing past the page column outside a table's own
scroll box (the UI conventions' "Product facts"; a wide table scrolls in its
own region, UI-R-030), passes axe in light and dark (UI-A-002), and keeps
the heading the base draws, with the About panel right after it where the
page has one. Each family notice in the page's content keeps its classic
level, its icon beside its words (UI-R-022): Hosted files' standing caution
a warning, the upload's confirmation information, a full library's reason
a warning; a file in use on Change placeholder name an error; Parish
settings' time zone caution a warning. A refused field says why under its
box (UI-R-011), and Parish logos' review dialog fits the window with its
buttons in view. What each page does is held by its own tests
(``test_hosted_files.py``, ``test_parish_settings_dialog.py``,
``test_branding_dialog.py`` and those they name).
"""

import pytest

from . import branding_components as logos
from . import hosted_file_components as hosted
from . import settings_components as settings
from .test_admin_notices import open_page
from .test_branding_dialog import answer_uploads, dialog_of, png
from .test_components import axe_violations
from .test_option_pages import transparent_png
from .waits import styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

FILES = "Hosted files"
RENAME = "Change placeholder name"
PARISH = "Parish settings"
LOGOS = "Parish logos"
# Each state and its heading: the library (with its upload's confirmation),
# its room nearly used up and full, Change placeholder name for an unused
# file and for one in use; Parish settings, and refused; Parish logos with
# none saved, saved from Basic and from Advanced, and each refused upload.
HEADINGS = {
    hosted.LIBRARY: FILES,
    f"{hosted.LIBRARY}-limits": FILES,
    f"{hosted.LIBRARY}-full": FILES,
    hosted.RENAME: RENAME,
    hosted.RENAME_USED: RENAME,
    settings.PARISH: PARISH,
    "/parish-settings-invalid": PARISH,
    logos.PAGE: LOGOS,
    logos.SETTLED: LOGOS,
    logos.ADVANCED_PAGE: LOGOS,
    logos.REFUSED: LOGOS,
    logos.REFUSED_SIZE: LOGOS,
}
# The pages with an About panel after the heading (Parish logos' went into
# its help topic, #3196).
ABOUT = {FILES}
# The level of each family notice a page draws in its content, in order.
LEVELS = {
    hosted.LIBRARY: ["warning", "info"],
    f"{hosted.LIBRARY}-limits": ["warning"],
    f"{hosted.LIBRARY}-full": ["warning", "warning"],
    hosted.RENAME_USED: ["danger"],
    settings.PARISH: ["warning"],
    "/parish-settings-invalid": ["warning"],
}
ICONS = {"warning": "i-warning", "danger": "i-error", "info": "i-check"}
# What only that state says, so a fixture that stops drawing its state
# fails here rather than passing on a page without it.
SAYS = {
    hosted.LIBRARY: "Uploaded parish-picnic.png as",
    f"{hosted.LIBRARY}-full": "The library is full",
    hosted.RENAME: "parish-map.pdf",
    hosted.RENAME_USED: "Sample campaign › Family welcome (page)",
    settings.PARISH: "Testing recipient: testing@example.org",
    logos.SETTLED: "Large logo",
    logos.REFUSED_SIZE: logos.SIZE_ERROR,
}

# The page's own layout: whether a classic sheet or body is drawn, whether
# the page scrolls sideways, every element whose right edge passes the page
# column's (outside a table's own scroll box, hidden words and a closed
# dialog), the heading, whether an About panel follows the page header
# (past an error summary), and each family notice in the page's content
# (not the page-wide notices above the header, nor the error summary): its
# level, its icon, and whether the icon stands beside the words.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden, dialog'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  let after = header.nextElementSibling;
  if (after?.matches('[data-error-summary]')) after = after.nextElementSibling;
  const box = (el) => el.getBoundingClientRect();
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || ''))
      || document.querySelector('.classic-body') !== null,
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    about: after?.matches('details[data-about-page]') ?? false,
    notices: [...document.querySelectorAll('main .page-header ~ * .notice, '
      + 'main .page-header ~ .notice')]
      .filter((n) => n.checkVisibility() && !n.closest('dialog')
        && !n.matches('[data-error-summary]'))
      .map((n) => {
        const icon = n.querySelector(':scope > svg.icon');
        const body = n.querySelector(':scope > .notice-body');
        return {
          level: [...n.classList].find((c) => c.startsWith('notice-'))
            ?.replace('notice-', ''),
          icon: icon?.querySelector('use').getAttribute('href').split('#')[1],
          beside: Boolean(icon && body) && box(icon).right <= box(body).left
            && box(icon).top < box(body).bottom && box(body).top < box(icon).bottom,
        };
      }),
  };
}"""


@pytest.fixture(autouse=True)
def images(page):
    """Serve every logo the pages draw (the fixture server has no files), so
    a state loads with no refused request."""
    body = transparent_png(64, 64)
    page.route(
        lambda url: "/branding/" in url or "/logos/assets/" in url,
        lambda route: route.fulfill(status=200, content_type="image/png", body=body),
    )


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(HEADINGS))
def test_each_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit (the UI conventions' "Product facts", UI-R-030) and
    UI-A-002 on the converted base: no classic sheet or body, no sideways
    scroll, nothing past the page column, the base's heading with the About
    panel right after it where the page has one, each notice at its classic
    level with its icon beside its words (UI-R-022), the words only that
    state says, no axe violation and no script error."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    layout = page.evaluate(LAYOUT)
    notices = layout.pop("notices")
    heading = HEADINGS[path]
    assert layout == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": heading,
        "about": heading in ABOUT,
    }
    found = [(n["level"], n["icon"], n["beside"]) for n in notices]
    assert found == [(level, ICONS[level], True) for level in LEVELS.get(path, [])]
    if path in SAYS:
        assert SAYS[path] in page.locator("main").inner_text()
    assert axe_violations(page, axe_source) == []
    assert problems == []


# A refused field's reserved error line and its box: the line with its
# words starts under the box, so the label sits on its box (UI-R-011).
UNDER = """(id) => {
  const box = document.getElementById(id);
  const line = document.getElementById(id + '_error')?.closest('.field-error-line')
    ?? box.parentElement.querySelector(':scope > .errorlist');
  return {
    said: line.textContent.trim().length > 0,
    under: line.getBoundingClientRect().top >= box.getBoundingClientRect().bottom - 0.5,
  };
}"""


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    ("path", "field"),
    [
        ("/parish-settings-invalid", "id_name"),
        (logos.REFUSED_SIZE, "id_favicon"),
    ],
)
def test_a_refused_field_says_why_under_its_box(
    page, component_origin, path, field, width
):
    """A refusal drawn again with the page (a refused Parish settings save, a
    refused logo size) says why on the field's line under its box."""
    open_page(page, component_origin, path, width=width)
    assert page.evaluate(UNDER, field) == {"said": True, "under": True}


# The open dialog's box and its buttons' within the window.
DIALOG = """() => {
  const dialog = document.querySelector('dialog[open]');
  const box = dialog.getBoundingClientRect();
  const buttons = [...dialog.querySelectorAll('button')]
    .filter((b) => b.checkVisibility())
    .map((b) => b.getBoundingClientRect());
  return {
    inside: box.left >= 0 && box.right <= innerWidth + 0.5,
    buttons: buttons.length > 0 && buttons.every(
      (b) => b.left >= box.left - 0.5 && b.right <= box.right + 0.5),
    sideways: dialog.scrollWidth > dialog.clientWidth + 1,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_logos_review_fits_the_window(
    page, component_origin, axe_source, width, scheme
):
    """Parish logos' review dialog, every size as it will appear, opens
    inside the window with its buttons in it and no sideways scroll, and
    passes axe in either scheme."""
    problems = open_page(page, component_origin, logos.PAGE, width=width, scheme=scheme)
    answer_uploads(page, component_origin)
    page.get_by_label("Parish logo").first.set_input_files(png())
    page.get_by_role("button", name="Upload and review logos").click()
    dialog = dialog_of(page)
    visible(dialog.locator("figure").first)
    assert page.evaluate(DIALOG) == {"inside": True, "buttons": True, "sideways": False}
    assert axe_violations(page, axe_source) == []
    assert problems == []
