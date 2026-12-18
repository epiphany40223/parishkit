"""Campaign settings and Create the campaign on the converted base (#2776).

A5c part 1 of #2420: both pages, and the Campaign setup stepper and its
action row on them, stand on admin-page.html in the family look. Each state
here loads no ui-v1.css or stepper-v1.css, fits 1366 and 320 px with no
sideways page scroll (UI-R-030), passes axe in light and dark (UI-A-002),
and keeps the heading the base draws, with no About panel after it (its
words are in the campaign-settings help topic, #3196).
Their behaviour (the change and complete gates, the review dialog, the
direct save, the live end-date check, the work status, the Families count,
the step bar and the discard question) is the existing browser and
database tests', unchanged. The shared rules these pages added leave
other converted pages' own notices and panels as their sheets draw them.
"""

import pytest

from . import campaign_create_components as create
from . import campaign_settings_components as settings
from . import campaign_work_components as work
from . import home_overview_components as home
from . import review_wizard_components as review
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
    create.REFUSED_TWICE: "Create the campaign",
    create.APPLIED: "Create the campaign",
    create.FAMILIES: "Create the campaign",
}

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# (outside a table's own scroll region), what follows the page header (a
# refused form's error summary, then whether an About panel does), each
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
    with the base's heading and no About panel after it (#3196); a notice's
    icon stays beside its text, at 320 px too (Family components), and the
    stepper's primary keeps the action row's end (UI-R-040)."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    layout = page.evaluate(LAYOUT)
    assert layout == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": PAGES[path],
        "next": False,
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


# What the campaign pages' shared rules (stewardship-parts.css) must leave
# alone on other converted pages, as [found, expected] pairs: Home's Needs
# attention notice in each family level keeps that level's soft fill and
# border, and Review one at a time's start panel keeps the room and heading
# its own sheet (stewardship-review.css) gives it. Each expected value is
# the token itself, read off a probe in the same column.
UNTOUCHED = """() => {
  const probe = document.createElement('div');
  document.querySelector('main .page').append(probe);
  const token = (property, value) => {
    probe.style.cssText = `${property}: ${value}`;
    return getComputedStyle(probe).getPropertyValue(property);
  };
  const found = {};
  const notice = document.querySelector('.home-alerts > .notice-danger');
  for (const level of notice ? ['danger', 'warning'] : []) {
    notice.className = `notice notice-${level}`;
    const style = getComputedStyle(notice);
    found[`${level} fill`] = [
      style.backgroundColor, token('background-color', `var(--${level}-soft)`),
    ];
    found[`${level} border`] = [
      style.borderTopColor, token('border-top-color', `var(--${level}-border)`),
    ];
  }
  const panel = document.querySelector('.review-start');
  if (panel) {
    const style = getComputedStyle(panel);
    const heading = getComputedStyle(panel.querySelector(':scope > h2'));
    found['panel padding'] = [style.paddingTop, token('padding-top', 'var(--s5)')];
    found['panel inline padding'] = [
      style.paddingLeft, token('padding-left', 'var(--s5)'),
    ];
    found['heading size'] = [heading.fontSize, token('font-size', 'var(--text-lg)')];
    found['heading margin'] = [
      heading.marginBottom, token('margin-bottom', 'var(--s4)'),
    ];
  }
  probe.remove();
  return found;
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(("path", "count"), [(home.PATH, 4), (review.START_PATH, 4)])
def test_the_shared_rules_leave_other_pages_alone(
    page, component_origin, path, count, scheme
):
    """The bodiless-notice and bodiless-panel rules the campaign pages added
    (#2776 review) never reach another converted page's own notices or
    panels: Home's danger and warning notices keep their level's colours,
    never the information fill, and the review start panel keeps its own
    padding and heading size."""
    open_page(page, component_origin, path, width=1366, scheme=scheme)
    found = page.evaluate(UNTOUCHED)
    assert len(found) == count
    assert {name: pair[0] for name, pair in found.items()} == {
        name: pair[1] for name, pair in found.items()
    }


# The step indicator's look (#2971), as [found, expected] pairs where the
# expected value is a family token read off a probe in the same list: a
# flex row of steps with no list markers, each number a 24 px ring of 2 px,
# an upcoming step's ring in the muted text colour, a done step's filled
# with the accent and the current step's outlined in the accent on its soft
# tint, its words in the text colour at a weight of 600 or more. "lines" is
# how many lines the steps take, and how many steps.
FLOW = """() => {
  const list = document.querySelector('.flow-steps');
  const probe = document.createElement('div');
  list.append(probe);
  const token = (property, value) => {
    probe.style.cssText = `${property}: ${value}`;
    return getComputedStyle(probe).getPropertyValue(property);
  };
  const steps = [...list.querySelectorAll(':scope > li')];
  const ring = (state) => {
    const number = list.querySelector(`.flow-step-${state} .flow-step-number`);
    return number && getComputedStyle(number);
  };
  const found = {
    display: [getComputedStyle(list).display, 'flex'],
    markers: [
      steps.map((s) => getComputedStyle(s).listStyleType), ['none', 'none', 'none'],
    ],
  };
  const lines = new Set(steps.map((s) => Math.round(s.getBoundingClientRect().top)));
  steps.forEach((step, index) => {
    const number = step.querySelector('.flow-step-number');
    const box = number.getBoundingClientRect();
    const style = getComputedStyle(number);
    found[`ring ${index + 1}`] = [
      [Math.round(box.width), Math.round(box.height), style.borderTopWidth,
       style.borderBottomWidth, style.borderTopStyle, style.borderRadius],
      [24, 24, '2px', '2px', 'solid', '50%'],
    ];
  });
  const upcoming = ring('upcoming');
  if (upcoming) {
    found['upcoming ring'] = [
      upcoming.borderTopColor, token('color', 'var(--text-muted)'),
    ];
  }
  const done = ring('done');
  if (done) {
    found['done fill'] = [
      done.backgroundColor, token('background-color', 'var(--accent)'),
    ];
  }
  const current = ring('current');
  found['current ring'] = [current.borderTopColor, token('color', 'var(--accent)')];
  found['current fill'] = [
    current.backgroundColor, token('background-color', 'var(--accent-soft)'),
  ];
  const words = getComputedStyle(list.querySelector('.flow-step-current'));
  found['current text'] = [words.color, token('color', 'var(--text)')];
  found['current weight'] = [Number(words.fontWeight) >= 600, true];
  probe.remove();
  return {found, lines: [lines.size, steps.length]};
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    ("path", "keys"),
    [
        (settings.DRAFT, {"upcoming ring"}),
        (create.APPLIED, {"done fill"}),
    ],
)
def test_the_flow_steps_draw_as_one_row_of_numbered_rings(
    page, component_origin, path, keys, width, scheme
):
    """Make changes, Review, Apply above Campaign settings' open settings
    and Create the campaign's applied status (outside the Campaign setup
    stepper, which draws none, #2976) is one row of numbered rings on the
    converted base, as on a classic page, never a bare numbered list
    (#2971): each
    number a 24 px ring of 2 px (the classic sheet's width), the current
    step's in the accent on its soft tint with its words in the text
    colour and at least semibold, a done step's filled with it.
    At 320 px the three steps are wider than the column, so the row wraps
    as the classic one does, but never to one step a line."""
    open_page(page, component_origin, path, width=width, scheme=scheme)
    drawn = page.evaluate(FLOW)
    lines, count = drawn["lines"]
    assert count == 3
    assert lines == 1 if width >= 1024 else lines < count
    found = drawn["found"]
    assert (
        set(found)
        == {
            "display",
            "markers",
            "ring 1",
            "ring 2",
            "ring 3",
            "current ring",
            "current fill",
            "current text",
            "current weight",
        }
        | keys
    )
    assert {name: pair[0] for name, pair in found.items()} == {
        name: pair[1] for name, pair in found.items()
    }


# The page's top, in document order: which of the trail, the Campaign setup
# stepper, the step indicator and the heading it draws, and whether each
# drawn one sits wholly below the one before it.
TOP = """() => {
  const parts = {
    trail: 'main nav[aria-label="Breadcrumb"]',
    stepper: '#campaign-stepper',
    steps: '#flow-steps',
    heading: 'main .page-header h1',
  };
  const drawn = Object.entries(parts)
    .map(([name, selector]) => [name, document.querySelector(selector)])
    .filter(([, el]) => el && el.checkVisibility())
    .sort(([, a], [, b]) =>
      a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
  const below = drawn.slice(1).every(([, el], index) =>
    el.getBoundingClientRect().top
      >= drawn[index][1].getBoundingClientRect().bottom - 0.5);
  return {order: drawn.map(([name]) => name), below};
}"""


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    ("path", "order"),
    [
        (create.PAGE, ["trail", "stepper", "heading"]),
        (stepper.DIRECT_SETTINGS, ["trail", "stepper", "heading"]),
        (settings.DRAFT, ["trail", "steps", "heading"]),
        (create.APPLIED, ["trail", "steps", "heading"]),
    ],
)
def test_the_flow_steps_sit_under_the_trail_and_the_stepper(
    page, component_origin, path, order, width
):
    """The step indicator sits under the trail (admin-portal spec, Page
    shape: "a step indicator under the trail"), above the heading, never
    above the trail (#2971):
    Campaign settings and Create the campaign's applied status. Inside the
    Campaign setup wizard (Create the campaign, Campaign settings) the
    stepper sits there instead, the page's one step indicator (#2976)."""
    open_page(page, component_origin, path, width=width)
    assert page.evaluate(TOP) == {"order": order, "below": True}


# The error summary's links (#2971): how many, and the distance between
# each link's last line and the next link's first, centre to centre. A line
# of a link is under 24 px tall, so the next link's must sit 24 px away
# (UI-A-004; WCAG 2.5.8's spacing), whatever the lines' lengths: the
# summary's lines are links one to a line, not lines of running text.
CROWDED = """() => {
  const links = [...document.querySelectorAll('[data-error-summary] li > a')];
  const middle = (r) => r.top + r.height / 2;
  const apart = links.slice(1).map((link, index) => {
    const above = [...links[index].getClientRects()].at(-1);
    const below = link.getClientRects()[0];
    return Math.round((middle(below) - middle(above)) * 10) / 10;
  });
  return {links: links.length, crowded: apart.filter((d) => d < 24)};
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_error_summarys_links_are_24_px_apart(
    page, component_origin, axe_source, width, scheme
):
    """An error summary listing two fields keeps its links 24 px apart, one
    to a line (UI-A-004): its items sit a little apart (#2971), and axe's
    target-size check passes on it."""
    open_page(page, component_origin, create.REFUSED_TWICE, width=width, scheme=scheme)
    assert page.evaluate(CROWDED) == {"links": 2, "crowded": []}
    page.evaluate(axe_source)
    assert (
        page.evaluate(
            """async () => (await axe.run('[data-error-summary]', {
                runOnly: ['target-size'],
            })).violations.length"""
        )
        == 0
    )
