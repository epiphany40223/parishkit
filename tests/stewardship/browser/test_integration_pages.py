"""Integrations, an integration's settings and Change status on the
converted base (#3074).

A8 of #2420, slice 5: the three pages stand on admin-page.html in the family
look. Each state here loads no ui-v1.css, fits 1366 and 320 px with no
sideways page scroll (the refresh schedule's grid scrolls in its own box),
passes axe in light and dark (UI-A-002), and keeps the heading the base
draws. A key's and a backup check's or copy's outcome is told by its words
and its level's icon (UI-R-022), and a field's refusal coming moves nothing
(UI-R-011). The pages' behaviour is test_integration_review_dialog.py's,
test_live_status_in_place.py's, test_backup_test_access_in_place.py's,
test_refresh_schedule_editor.py's and test_change_status_cancel.py's,
unchanged.
"""

import pytest

from parishkit.stewardship.accounts.integration_forms import SLACK_CHANNEL
from parishkit.stewardship.backup_drive import FOLDER_LINK_REFUSALS

from . import backup_test_components as backup
from . import integration_dialog_components as dialog
from . import integration_page_components as pages
from . import live_status_components as live
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PARISHSOFT = "ParishSoft"
SLACK = "Slack notifications"
BACKUP = "Off-site backups (Google Drive)"
CHANGE = "Change status"
# Each state: its heading, and words only that state says, so a fixture that
# stops drawing its state fails here.
PAGES = {
    "/integrations": ("Integrations", "ParishSoft"),
    pages.LIST: ("Integrations", "It is normally set up during initial setup."),
    pages.LIST_STATES: ("Integrations", "Status unavailable"),
    pages.LIST_REASONS: ("Integrations", "Check it in Background work"),
    pages.PARISHSOFT: (PARISHSOFT, "this key reached 3 organizations"),
    "/integration-settings": (PARISHSOFT, "did not accept the new API key"),
    "/integration-settings-late": (PARISHSOFT, "minutes late"),
    "/refresh-schedule": (PARISHSOFT, "Your current schedule, shown as rules."),
    dialog.PARISHSOFT_KEY: (PARISHSOFT, "ParishSoft organization:"),
    dialog.SLACK_REFUSED: (SLACK, "Enter a Slack channel ID"),
    dialog.SLACK_UNSELECTED: (SLACK, "switching to it did not finish"),
    dialog.SLACK_PENDING: (SLACK, "This page updates by itself."),
    dialog.SLACK_KEYED: (SLACK, "Key updated."),
    "/slack-not-set-up": (SLACK, "Slack is not set up."),
    "/slack-key-unavailable": (SLACK, "temporarily unavailable"),
    backup.TESTED: (BACKUP, "Checking access to the folder"),
    pages.BACKUP_FAILED: (BACKUP, "could not be copied to Google Drive"),
    "/backup-no-workspace": (BACKUP, "Set up Google Workspace mail first"),
    pages.GOOGLE: ("Google Workspace mail", "New service-account key (JSON)"),
    "/configuration-request": (CHANGE, "Applying your change"),
    live.CHANGE_STUCK: (CHANGE, "Cancel this change"),
    live.CHANGE_CANCELLED: (CHANGE, "Cancellation recorded"),
    "/live-change-applied": (CHANGE, "Applied"),
    "/campaign-settings-change-not-applied": (CHANGE, "Not applied"),
}

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# (outside a box that scrolls on its own), the heading, whether the page's
# own content (Off-site backups' help among it) follows the page header with
# no About panel between (#3196 moved the panels into help), and each family
# notice that lacks its icon or body or whose icon is not beside its text.
LAYOUT = """() => {
  const shown = (selector) => [...document.querySelectorAll(selector)]
    .filter((el) => el.checkVisibility() && el.getBoundingClientRect().height);
  const box = (el) => el.getBoundingClientRect();
  const own = (el) => !el.closest('.schedule-grid-scroll, .visually-hidden');
  const column = box(document.querySelector('main .page'));
  const header = document.querySelector('main .page-header');
  // Several organizations' notice keeps its plain markup, which System
  // health draws too (parishsoft-organizations.html).
  const apart = shown(':is(.integration-page, .change-page) :is('
    + '.notice-info, .notice-success, .notice-warning, .notice-danger)'
    + ':not([data-parishsoft-organizations])')
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon');
      const body = n.querySelector(':scope > .notice-body');
      if (!icon || !body) return true;
      return !(box(icon).right <= box(body).left && box(icon).top < box(body).bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: shown('main .page *').filter(own)
      .filter((el) => box(el).right > column.right + 0.5)
      .map((el) => `${el.tagName}.${el.className}#${el.id}`).slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    first: header.nextElementSibling?.matches(
      '.integration-page, .change-page') ?? false,
    apart,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_the_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit and UI-A-002 on the converted base, in every state:
    no classic sheet, nothing past the page column, no axe violation, the
    base's heading with the page's own content after it, and each notice
    with its icon beside its text (UI-R-022)."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    heading, words = PAGES[path]
    assert page.evaluate(LAYOUT) == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": heading,
        "first": True,
        "apart": [],
    }
    assert words in page.locator("main .page").inner_text()
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("width", [320, 375])
@pytest.mark.parametrize(
    "path",
    [
        pages.LIST,
        pages.LIST_STATES,
        pages.LIST_REASONS,
        pages.PARISHSOFT,
        pages.BACKUP_FAILED,
        dialog.SLACK_UNSELECTED,
    ],
)
def test_larger_text_on_a_phone_never_widens_the_page(
    page, component_origin, path, width
):
    """With text half as large again, the rows, notices, fields and buttons
    still keep to the page (the grid scrolls in its own box)."""
    open_page(page, component_origin, path, width=width)
    styled(page)
    page.evaluate("document.documentElement.style.fontSize = '150%'")
    layout = page.evaluate(LAYOUT)
    assert (layout["sideways"], layout["past"]) == (False, [])


# Each status notice's level and icon, in the order drawn.
LEVELS = """() => [...document.querySelectorAll('#integration-status :is('
    + '.notice-info, .notice-success, .notice-warning, .notice-danger)')]
  .map((n) => [n.className, n.querySelector(':scope > .icon use')
    .getAttribute('href').split('#')[1]])"""
OUTCOMES = {
    "/integration-settings": [["notice notice-danger", "i-error"]],
    dialog.SLACK_UNSELECTED: [["notice notice-danger", "i-error"]],
    dialog.SLACK_PENDING: [["notice notice-info", "i-info"]],
    dialog.SLACK_KEYED: [["notice notice-success", "i-ok"]],
    backup.TESTED: [
        ["notice notice-info", "i-info"],
        ["notice notice-success", "i-ok"],
    ],
    backup.SETTLED: [
        ["notice notice-success", "i-ok"],
        ["notice notice-success", "i-ok"],
    ],
    pages.BACKUP_FAILED: [
        ["notice notice-danger", "i-error"],
        ["notice notice-danger", "i-error"],
    ],
    # A check that got no answer is danger; copies turned off are info.
    pages.BACKUP_UNANSWERED: [
        ["notice notice-danger", "i-error"],
        ["notice notice-info", "i-info"],
    ],
    # A check of the saved folder names no folder, so it is the running
    # line alone, with no notice; no copy yet is info.
    pages.BACKUP_CHECKING: [["notice notice-info", "i-info"]],
}
# The pages whose check still runs, each drawing the shared running line.
RUNNING = (backup.TESTED, dialog.SLACK_PENDING, pages.BACKUP_CHECKING)
# Words of the lines only these states draw, so a fixture that stops drawing
# its state fails here.
OUTCOME_WORDS = {
    pages.BACKUP_UNANSWERED: ("Test access:", "Off-site copies are turned off."),
    pages.BACKUP_CHECKING: (
        "Checking access to the folder",
        "No backup has been copied off-site yet.",
    ),
}


@pytest.mark.parametrize("path", sorted(OUTCOMES))
def test_each_outcome_is_a_notice_of_its_level(page, component_origin, path):
    """UI-R-022: a key's and a backup's outcome is told by words, its level's
    colour and its icon; a check that runs is the shared running line, never
    inside a notice, and a finished key change's action is in its notice."""
    open_page(page, component_origin, path, width=1366)
    styled(page)
    assert page.evaluate(LEVELS) == OUTCOMES[path]
    assert page.locator("#integration-status .notice .live-running").count() == 0
    running = page.locator("#integration-status .live-running")
    assert running.count() == (1 if path in RUNNING else 0)
    status = page.locator("#integration-status").inner_text()
    assert all(words in status for words in OUTCOME_WORDS.get(path, ()))
    for action in ("#integration-finish", "#integration-status form[data-in-place]"):
        found = page.locator(action)
        if found.count():
            assert found.evaluate("form => form.matches('.notice > .notice-action')")


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_a_refused_field_moves_nothing(page, component_origin, width):
    """UI-R-011: the channel ID's error line is under its box and keeps its
    room while empty, so Save sits where it was when a refusal shows; the
    label is on its help line and the box under them. On a phone, where the
    refusal takes a second line, the reserved line already holds both."""
    save = "#integration-form button[type=submit]"
    open_page(page, component_origin, dialog.SLACK, width=width)
    styled(page)
    before = page.locator(save).bounding_box()["y"]
    open_page(page, component_origin, dialog.SLACK_REFUSED, width=width)
    styled(page)
    assert page.locator(save).bounding_box()["y"] == pytest.approx(before, abs=0.5)
    field = page.locator("#id_channel_id")
    line = page.locator("#id_channel_id_error").locator("xpath=..")
    help_line = page.locator("#id_channel_id_helptext")
    assert help_line.bounding_box()["y"] < field.bounding_box()["y"]
    assert line.bounding_box()["y"] >= (
        field.bounding_box()["y"] + field.bounding_box()["height"] - 0.5
    )


# Each field with a reserved error line, its page, and every refusal the
# line can say there.
REFUSALS = {
    "id_channel_id": (dialog.SLACK, (SLACK_CHANNEL.message,)),
    "id_target": (backup.PAGE, FOLDER_LINK_REFUSALS),
}
# The line's height empty, then holding ``text``, put back empty after.
SAY = """([id, text]) => {
  const list = document.getElementById(id + '_error');
  const line = list.parentElement;
  const empty = line.getBoundingClientRect().height;
  list.hidden = false;
  const item = document.createElement('li');
  item.textContent = text;
  list.replaceChildren(item);
  const said = line.getBoundingClientRect().height;
  list.hidden = true;
  list.replaceChildren(document.createElement('li'));
  return [empty, said];
}"""


@pytest.mark.parametrize("width", [320, 390, 1366])
@pytest.mark.parametrize("field", sorted(REFUSALS))
def test_each_refusal_fits_its_fields_reserved_line(
    page, component_origin, field, width
):
    """UI-R-011: the channel ID's and the folder link's reserved error lines
    keep room for the longest refusal each can say, so one that wraps on a
    phone moves nothing below (the fields' error_sizes)."""
    path, refusals = REFUSALS[field]
    open_page(page, component_origin, path, width=width)
    styled(page)
    for text in refusals:
        empty, said = page.evaluate(SAY, [field, str(text)])
        assert said == pytest.approx(empty, abs=0.5), text


@pytest.mark.parametrize("width", [320, 1366])
def test_a_secret_fields_show_keeps_its_place(page, component_origin, width):
    """The key's Show shares the field's row and keeps the longer word's
    width, so Hide moves nothing (UI-R-011)."""
    open_page(page, component_origin, dialog.SLACK, width=width)
    styled(page)
    field = page.locator("#id_candidate").bounding_box()
    button = page.locator("[data-secret-reveal]")
    shown = button.bounding_box()
    assert shown["x"] >= field["x"] + field["width"]
    assert abs(shown["y"] - field["y"]) <= 0.5
    button.click()
    assert page.locator("#id_candidate").get_attribute("type") == "text"
    assert button.bounding_box() == pytest.approx(shown, abs=0.5)


# The space under each disclosure's summary, every disclosure opened.
SUMMARY_GAPS = """() => Object.fromEntries(
  [...document.querySelectorAll(
    '.integration-page :is(.integration-disclosure, .schedule-text)')].map((part) => {
    part.open = true;
    const summary = part.querySelector(':scope > summary');
    const below = summary.nextElementSibling.getBoundingClientRect().top;
    return [summary.textContent.trim(), below - summary.getBoundingClientRect().bottom];
  }))"""


@pytest.mark.parametrize(
    "path,name",
    [
        (pages.BACKUP_FAILED, "One-time setup in Google (for your Google Workspace"),
        ("/refresh-schedule", "Edit as text"),
    ],
)
def test_a_disclosure_has_the_shared_chevron_and_its_gap(
    page, component_origin, path, name
):
    """Off-site backups' Google steps and the schedule's Edit as text open
    as the family's other disclosures do: the shared chevron before the
    summary, and room under it."""
    open_page(page, component_origin, path, width=1366)
    styled(page)
    gaps = page.evaluate(SUMMARY_GAPS)
    ((summary, gap),) = [(k, v) for k, v in gaps.items() if k.startswith(name)]
    assert gap >= 8
    chevron = page.locator(f"summary:has-text('{summary}')").evaluate(
        "s => getComputedStyle(s, '::before').transform"
    )
    assert chevron not in ("", "none")


@pytest.mark.parametrize("width", [320, 1366])
def test_the_integration_list_is_one_panels_table(page, component_origin, width):
    """Every integration is a row of one panel's table, the rows apart, with
    its state under a Status heading (#3419), and every one with a settings
    page links to it."""
    open_page(page, component_origin, pages.LIST, width=width)
    styled(page)
    headings = page.locator(".integration-page .panel thead th")
    assert headings.all_inner_texts() == ["Integration", "Status"]
    rows = page.locator(".integration-page .panel tbody tr")
    assert rows.count() == 6
    # The rows touch. Firefox rounds the edges, so two may seem to overlap by
    # a tiny part of a pixel; half a pixel or more is a real overlap (#3462).
    gaps = rows.evaluate_all(
        "rows => rows.slice(1).map((row, i) => row.getBoundingClientRect().top"
        " - rows[i].getBoundingClientRect().bottom)"
    )
    assert len(gaps) == 5 and min(gaps) > -0.5, gaps
    # Outgoing email addresses alone has no page of its own to link.
    assert rows.locator("a").count() == 7
