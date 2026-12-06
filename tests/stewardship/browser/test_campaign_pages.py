"""Campaign settings and Create the campaign on the converted base (#2776).

A5c part 1 of #2420: both pages, and the Campaign setup stepper and its
action row on them, stand on admin-page.html in the family look. Each state
here loads no ui-v1.css or stepper-v1.css, fits 1366 and 320 px with no
sideways page scroll (UI-R-030), passes axe in light and dark (UI-A-002),
and keeps the heading the base draws with its About panel first after it.
Their behaviour (the change and complete gates, the review dialog, the
direct save, the live end-date check, the work status, the Families count,
the step bar and the discard question) is the existing browser and
database tests', unchanged.
"""

import pytest

from . import campaign_create_components as create
from . import campaign_settings_components as settings
from . import campaign_work_components as work
from . import stepper_components as stepper
from .test_admin_notices import open_page
from .test_components import axe_violations

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each page state and its heading.
PAGES = {
    settings.DRAFT: "Campaign settings",
    settings.DRAFT_SCHEDULED: "Campaign settings",
    settings.LIVE: "Campaign settings",
    settings.LOCKED: "Campaign settings",
    work.HELD: "Campaign settings",
    stepper.DIRECT_SETTINGS: "Campaign settings",
    create.PAGE: "Create the campaign",
    create.REFUSED: "Create the campaign",
    create.APPLIED: "Create the campaign",
    create.FAMILIES: "Create the campaign",
}

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# (outside a table's own scroll region), what follows the page header (a
# refused form's error summary, then the About panel), each
# family notice whose icon is not beside its text, and, with the stepper,
# whether its action row's primary sits at the row's end.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden, .setup-sr-only'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const after = header.nextElementSibling;
  const apart = [...document.querySelectorAll('.campaign-page .notice')]
    .filter((n) => n.checkVisibility() && n.querySelector(':scope > .icon'))
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon').getBoundingClientRect();
      const body = n.querySelector(':scope > .notice-body').getBoundingClientRect();
      return !(icon.right <= body.left && icon.top < body.bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  const row = document.querySelector('#campaign-step-actions');
  const next = row?.querySelector(':scope > [data-nav-slot="next"]');
  return {
    classic: [...document.styleSheets]
      .some((s) => /ui-v1\\.css|stepper-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    next: (after?.matches('[data-error-summary]') ? after.nextElementSibling : after)
      ?.matches('details[data-about-page]') ?? false,
    apart,
    primaryAtEnd: !next || Math.abs(
      next.getBoundingClientRect().right - row.getBoundingClientRect().right
    ) < 1,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_campaign_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """UI-R-030 and UI-A-002 on the converted base: no classic sheet, no
    sideways scroll, nothing past the page column, and no axe violation,
    with the base's heading and the About panel right after it; a notice's
    icon stays beside its text, at 320 px too (Family components), and the
    stepper's primary keeps the action row's end (UI-R-040)."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    layout = page.evaluate(LAYOUT)
    assert layout == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": PAGES[path],
        "next": True,
        "apart": [],
        "primaryAtEnd": True,
    }
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("width", [320, 1366])
def test_the_stepper_draws_in_the_family_look(page, component_origin, width):
    """The stepper's sheet, not the classic one, draws it on a converted page:
    the step bar's segments are 44 px targets in one row, and exactly one
    copy of the step list shows (the disclosure below 64rem, the open list
    from it), so the switch moves nothing (#1404)."""
    open_page(page, component_origin, stepper.DIRECT_SETTINGS, width=width)
    found = page.evaluate(
        """() => {
          const links = [...document.querySelectorAll('.setup-track a')];
          const top = (a) => Math.round(a.getBoundingClientRect().top);
          const tops = new Set(links.map(top));
          const shown = (s) => document.querySelector(s).checkVisibility();
          return {
            sheet: [...document.styleSheets]
              .some((s) => (s.href || '').endsWith('stewardship-stepper.css')),
            tall: links.every((a) => a.getBoundingClientRect().height >= 44),
            rows: tops.size,
            list: shown('#campaign-stepper-list'),
            wide: shown('.setup-stepper-wide'),
          };
        }"""
    )
    assert found == {
        "sheet": True,
        "tall": True,
        "rows": 1,
        "list": width < 1024,
        "wide": width >= 1024,
    }
