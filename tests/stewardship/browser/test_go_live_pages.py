"""Go live, Testing responses and Production activation converted (#2775).

A5c part 5 of #2420: Go live's Check, Prepare and Confirm Production steps,
Testing responses and Production activation stand on admin-page.html in
the family look. Each state here loads no ui-v1.css or stepper-v1.css, fits
1366 and 320 px with no sideways page scroll (UI-R-030), passes axe in light
and dark (UI-A-002) and keeps the heading the base draws with no About
panel after it (#3196). Go live's step bar is the page's only step indicator
(no Campaign setup stepper, no flow steps), its state is a family panel and
the action row keeps its primary at the row's end. The stage boxes take the
family's status colours, and each review dialog (Start go-live, Stop
go-live, Confirm Production, Cancel go-live) opens inside the window at the
review width, its title and buttons in view, its caution in the warning
tone with the warning icon and its typed field's label on its box.
Production activation's action row keeps one height in every state, with
Cancel go-live alone right under its rule. Their behaviour (live updates,
the in-place commands, the dialogs' gates and Apply, the reserved lines) is
the existing browser and database tests', unchanged.
"""

import pytest

from . import go_live_families_components as families
from .go_live_components import CONFIRM, GO_LIVE, PREPARE, PRODUCTION
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

GO = "Go live"
TESTING = "Testing responses"
ACTIVATION = "Production activation"
# Each page state, its heading and how many step bars it draws: every Go
# live step one, Production activation one while initial mail is prepared
# (Step 4 of 4), Testing responses none.
PAGES = {
    "/go-live": (GO, 1),
    "/go-live-problems": (GO, 1),
    "/go-live-unchecked": (GO, 1),
    "/go-live-failed": (GO, 1),
    GO_LIVE: (GO, 1),
    "/go-live-back": (GO, 1),
    "/go-live-closed": (GO, 1),
    "/go-live-started": (GO, 1),
    "/go-live-stopping": (GO, 1),
    "/go-live-stop-failed": (GO, 1),
    "/go-live-stopped": (GO, 1),
    PREPARE: (GO, 1),
    "/go-live-prepare-refresh": (GO, 1),
    "/go-live-prepare-links": (GO, 1),
    "/go-live-prepare-failed": (GO, 1),
    "/go-live-prepare-again": (GO, 1),
    "/go-live-prepare-ready": (GO, 1),
    "/go-live-prepare-closed": (GO, 1),
    "/go-live-prepare-stopped": (GO, 1),
    CONFIRM: (GO, 1),
    "/go-live-confirm-scheduled": (GO, 1),
    "/go-live-confirm-problems": (GO, 1),
    "/go-live-confirm-hold": (GO, 1),
    "/go-live-confirm-closed": (GO, 1),
    "/go-live-confirm-moved": (GO, 1),
    "/go-live-confirm-stopped": (GO, 1),
    "/go-live-confirm-not-started": (GO, 1),
    "/go-live-confirm-confirmed": (GO, 1),
    PRODUCTION: (ACTIVATION, 1),
    "/production-preparing": (ACTIVATION, 1),
    "/production-retrying": (ACTIVATION, 1),
    "/production-prepared": (ACTIVATION, 0),
    "/production-scheduled": (ACTIVATION, 0),
    "/production-scheduled-paused": (ACTIVATION, 0),
    "/production-started": (ACTIVATION, 0),
    "/production-closed": (ACTIVATION, 0),
    families.PATH: (TESTING, 0),
    "/go-live-families-none": (TESTING, 0),
}

# The page's own layout, as test_option_pages.py reads it: whether a
# classic sheet is loaded, whether the page scrolls sideways, every element
# whose right edge passes the page column's, the heading, whether the About
# panel follows the page header, the step indicators drawn (Go live's step
# bar, the Campaign setup stepper, the flow steps), whether the state is a
# family panel, and whether the action row's primary sits at the row's end.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.visually-hidden, .setup-sr-only'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const step = document.querySelector('.go-live-page .go-live-step');
  const row = document
    .querySelector('[data-go-live-actions], [data-production-actions]');
  const next = row?.querySelector(':scope > [data-nav-slot="next"]');
  return {
    classic: [...document.styleSheets]
      .some((s) => /ui-v1\\.css|stepper-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    next: header.nextElementSibling?.matches('details[data-about-page]') ?? false,
    bars: document.querySelectorAll('.go-live-page nav.setup-stepper').length,
    others: document.querySelectorAll('#campaign-stepper, #flow-steps').length,
    panel: !step || (step.matches('.panel')
      && getComputedStyle(step).borderTopStyle === 'solid'
      && parseFloat(getComputedStyle(step).paddingTop) > 0),
    primaryAtEnd: !next || Math.abs(
      next.getBoundingClientRect().right - row.getBoundingClientRect().right
    ) < 1,
  };
}"""

EXPECTED = {
    "classic": False,
    "sideways": False,
    "past": [],
    # No About panel after the heading: its words are in the go-live and
    # production-activation help topics (#3196).
    "next": False,
    "others": 0,
    "panel": True,
    "primaryAtEnd": True,
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_go_live_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """UI-R-030 and UI-A-002 on the converted base: no classic sheet, no
    sideways scroll, nothing past the page column, and no axe violation,
    with the base's heading and no About panel after it (#3196); Go live's
    step bar is the only step indicator, the state a family panel, and the
    action row's primary keeps the row's end (UI-R-040)."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    heading, bars = PAGES[path]
    assert page.evaluate(LAYOUT) == EXPECTED | {"heading": heading, "bars": bars}
    assert axe_violations(page, axe_source) == []
    assert problems == []


# Each stage box's background and border, and the family colours each state
# takes (UX conventions, "Stage boxes"): the probe resolves the tokens in
# the page's scheme.
BOXES = """() => {
  const probe = document.createElement('div');
  document.querySelector('.stage-boxes').append(probe);
  const token = (name) => {
    probe.style.backgroundColor = `var(${name})`;
    return getComputedStyle(probe).backgroundColor;
  };
  const tones = {
    waiting: token('--surface'),
    active: token('--warning-soft'),
    done: token('--accent-soft'),
    failed: token('--danger-soft'),
  };
  probe.remove();
  return [...document.querySelectorAll('.stage-boxes > li')].map((box) => {
    const state = box.dataset.stageState;
    return [state, getComputedStyle(box).backgroundColor === tones[state]];
  });
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(
    ("path", "states"),
    [
        (PREPARE, ["active", "waiting", "waiting"]),
        ("/go-live-prepare-links", ["done", "done", "failed"]),
        ("/go-live-prepare-failed", ["failed", "waiting", "waiting"]),
        ("/production-prepared", ["done", "done", "active"]),
    ],
)
def test_the_stage_boxes_take_the_familys_status_colours(
    page, component_origin, path, states, scheme
):
    """Not started keeps the page's surface, In progress the warning tone,
    Done the accent's and Failed the danger tone, in light and dark; the
    words carry the state, the colour only repeats it."""
    open_page(page, component_origin, path, width=1366, scheme=scheme)
    assert page.evaluate(BOXES) == [[state, True] for state in states]


# A dialog's place, whether its parts are in view, its caution's background
# against the family's warning tone and its warning icon beside its body
# (UI-R-022: a word, a shape and a colour), and whether a typed field's
# label sits on its box, with no empty line between them.
DIALOG = """(dialog) => {
  const box = dialog.getBoundingClientRect();
  const inView = (el) => {
    const r = el.getBoundingClientRect();
    return r.top >= box.top && r.bottom <= box.bottom
      && r.top >= 0 && r.bottom <= window.innerHeight;
  };
  const probe = document.createElement('div');
  probe.style.backgroundColor = 'var(--warning-soft)';
  dialog.append(probe);
  const warning = getComputedStyle(probe).backgroundColor;
  probe.remove();
  const caution = dialog.querySelector('.dialog-body .notice');
  const input = dialog.querySelector('.dialog-body input[data-review-require]');
  const label = input && dialog.querySelector(`label[for="${input.id}"]`);
  const gap = label
    ? input.getBoundingClientRect().top - label.getBoundingClientRect().bottom
    : 0;
  return {
    left: box.left, right: box.right, width: box.width,
    title: inView(dialog.querySelector('h2')),
    apply: inView(dialog.querySelector('[data-confirm-accept]')),
    cancel: inView(dialog.querySelector('[data-confirm-cancel]')),
    caution: caution && {
      tone: getComputedStyle(caution).backgroundColor === warning,
      icon: !!caution
        .querySelector(':scope > svg.icon > use[href$="#i-warning"]'),
      body: !!caution.querySelector(':scope > .notice-body'),
    },
    labelOnBox: gap >= 0 && gap < 12,
  };
}"""

# Each dialog: the page that opens it, its button, the dialog's name and
# whether it has a caution about what cannot be undone (each does: Stop
# go-live's "Testing data already deleted is not restored." is the
# family's irreversible caution too, UI-R-024, #3056).
DIALOGS = {
    "start": (GO_LIVE, "Start go-live", "Start going live?", True),
    "stop": (PREPARE, "Stop go-live", "Stop going live?", True),
    "confirm": (CONFIRM, "Confirm Production", "Go live now?", True),
    "cancel": ("/production-scheduled", "Cancel go-live", "Cancel go-live?", True),
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("which", sorted(DIALOGS))
def test_each_review_dialog_fits_with_its_buttons_in_view(
    page, component_origin, axe_source, which, width, scheme
):
    """Each review opens in the review dialog inside the window, at the
    review width on a laptop, as the classic review dialog did; its title,
    Apply and Cancel are in view, a caution about what cannot be undone
    keeps the warning tone with the warning icon beside its body (UI-R-022),
    a typed field's label sits on its box, and axe finds nothing (UX
    conventions, "Review dialog")."""
    path, button, name, caution = DIALOGS[which]
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    page.get_by_role("button", name=button, exact=True).click()
    dialog = page.get_by_role("dialog", name=name)
    visible(dialog)
    found = dialog.evaluate(DIALOG)
    assert found["left"] >= 0 and found["right"] <= width
    assert found["title"] and found["apply"] and found["cancel"]
    assert found["labelOnBox"]
    expected = {"tone": True, "icon": True, "body": True} if caution else None
    assert found["caution"] == expected
    if width == 1366:
        # The review dialog's 44rem, not the confirmation dialog's 34rem.
        assert round(found["width"]) == 704
    assert axe_violations(page, axe_source) == []
    assert problems == []


# Production activation's action row: its height, and how far below the
# row's top (its rule) each button in it starts.
ACTION_ROW = """() => {
  const row = document.querySelector('[data-production-actions]');
  const top = row.getBoundingClientRect().top;
  return {
    height: Math.round(row.getBoundingClientRect().height),
    buttons: [...row.querySelectorAll('button')]
      .map((b) => b.getBoundingClientRect().top - top),
  };
}"""


@pytest.mark.parametrize("width", [320, 600, 1366])
def test_production_activations_row_keeps_a_buttons_height_when_empty(
    page, component_origin, width
):
    """Production activation's action row is as tall with Retry as without
    it, and with Cancel go-live alone, so Retry going away in a live update
    moves nothing below the row (no layout shift; test_production_activation.py
    holds the lines above it). Cancel go-live alone sits where Retry does,
    right under the row's rule, with no empty row above it where the
    narrow action row moves its middle slot to a second row."""
    rows = {}
    for path in (
        PRODUCTION,
        "/production-retrying",
        "/production-prepared",
        "/production-scheduled",
        "/production-scheduled-paused",
    ):
        open_page(page, component_origin, path, width=width)
        rows[path] = page.evaluate(ACTION_ROW)
    assert len({row["height"] for row in rows.values()}) == 1, rows
    offsets = {round(top) for row in rows.values() for top in row["buttons"]}
    # The row's 1 px rule and its padding: every button starts there.
    assert len(offsets) == 1 and offsets.pop() <= 18, rows
    assert len(rows["/production-scheduled"]["buttons"]) == 1, rows
