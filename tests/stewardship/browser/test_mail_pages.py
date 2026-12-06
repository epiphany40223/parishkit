"""The mail control pages on the converted base (#2766, A5m of #2420).

Pause and resume mail, the Mail queue (with Stop this send and Send to the
rest), Family email history, Family portal availability and Families on the
form now stand on admin-page.html in the family look. Each state here loads
no ui-v1.css, fits 1366 and 320 px with no sideways page scroll (UI-R-030),
passes axe in light and dark (UI-A-002), and keeps the heading the base
draws with its About panel first after it. Their behaviour (previews,
Confirm, Stop this send and Send to the rest in place, polls and re-reads)
is test_send_progress.py's, test_delivery_pause.py's, test_auto_refresh.py's
and the database tests', unchanged.
"""

import pytest

from .send_history_components import PAGE as HISTORY
from .send_progress_components import (
    FINISHED,
    PAGE,
    REST_PAGE,
    REST_PREVIEW,
    STOP_PAGE,
    STOP_PREVIEW,
)
from .test_admin_notices import open_page
from .test_components import axe_violations

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each page state and its heading.
PAGES = {
    "/delivery-pause": "Pause and resume mail",
    "/delivery-resume-check": "Pause and resume mail",
    "/delivery-resolve-stuck": "Pause and resume mail",
    "/delivery-testing-resume": "Pause and resume mail",
    PAGE: "Mail queue",
    FINISHED: "Mail queue",
    STOP_PAGE: "Mail queue",
    STOP_PREVIEW: "Mail queue",
    REST_PAGE: "Mail queue",
    REST_PREVIEW: "Mail queue",
    HISTORY: "Family email history",
    "/family-portal": "Family portal availability",
    "/presence": "Families on the form now",
}

# The page's own layout: whether ui-v1.css is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# (outside a table's own scroll region), what follows the page header, and
# each family notice whose icon is not beside its text.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const apart = [...document.querySelectorAll('.mail-page .notice')]
    .filter((n) => n.checkVisibility() && n.querySelector(':scope > .icon'))
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon').getBoundingClientRect();
      const body = n.querySelector(':scope > .notice-body').getBoundingClientRect();
      return !(icon.right <= body.left && icon.top < body.bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  return {
    classic: [...document.styleSheets]
      .some((s) => (s.href || '').includes('ui-v1.css')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    next: header.nextElementSibling?.matches('details[data-about-page]') ?? false,
    apart,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_mail_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """UI-R-030 and UI-A-002 on the converted base: no classic sheet, no
    sideways scroll, nothing past the page column, and no axe violation,
    with the base's heading and the About panel right after it; a notice's
    icon stays beside its text, at 320 px too (Family components)."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    layout = page.evaluate(LAYOUT)
    assert layout == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": PAGES[path],
        "next": True,
        "apart": [],
    }
    assert axe_violations(page, axe_source) == []
    assert problems == []
