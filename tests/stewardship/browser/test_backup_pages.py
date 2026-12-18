"""The System group's backup pages on the converted base (#3074).

A8 of #2420, slice 1: Backup encryption key and Restore review stand on
admin-page.html in the family look. Each state here loads no ui-v1.css, fits
1366 and 320 px with no sideways page scroll (the UI conventions' "Product
facts"; a wide table scrolls inside its own region, UI-R-030), passes axe in
light and dark (UI-A-002), and keeps the heading the base draws with its
About panel (Restore review's; Backup encryption key's went into its help
topic, #3196) first after it. Every family notice has its icon beside its text
(UI-R-022), and the key page's reserved lines and its hidden Clear the field
keep their room (UI-R-011). Their behaviour is test_backup_key_dialog.py's,
test_backup_key_opened.py's, test_backup_key_steps.py's and
test_restore_review.py's, unchanged.
"""

import pytest

from . import integration_dialog_components as keys
from . import restore_review_components as restore
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

KEY = "Backup encryption key"
REVIEW = "Restore review"
# Each page state: its heading, and words only that state says, so a fixture
# that stops drawing its state fails here rather than passing without it.
PAGES = {
    keys.BACKUP_KEY: (KEY, "Replace the key"),
    keys.BACKUP_KEY_REFUSED: (KEY, "not one whole public key"),
    keys.BACKUP_KEY_PROOF: (KEY, "Prove you have the new private key"),
    keys.BACKUP_KEY_WRONG: (KEY, "That code does not match."),
    keys.BACKUP_KEY_EXPIRED: (KEY, "This code has expired"),
    keys.BACKUP_KEY_WAITING: (KEY, "The key changed with a recent backup."),
    keys.BACKUP_KEY_OPENED: (KEY, "Recorded: the newest backup"),
    restore.PAGE: (REVIEW, "52 emails still need a hold"),
    restore.TESTING: (REVIEW, "so no Family email is held"),
    restore.LISTED: (REVIEW, "Found 52 more emails"),
    restore.GROUP_PREVIEW: (REVIEW, "Assume 10 emails were sent"),
    restore.RESEND_PREVIEW: (REVIEW, "Send 40 emails again"),
    restore.SETTLED: (REVIEW, "12 held emails settled."),
    restore.RELEASE_PREVIEW: (REVIEW, "As things stand now:"),
    restore.RELEASE_BLOCKED: (REVIEW, "can't be released yet"),
    restore.SIGNED_OUT: (REVIEW, "Your sign-in has ended"),
    restore.CHANGED: (REVIEW, "Something changed since you looked"),
    restore.SUPERSEDED: (REVIEW, "would arrive out of order"),
    restore.BLOCKED: (REVIEW, "can only be assumed sent"),
}

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# (outside a table's own scroll region), the heading, whether the About panel
# follows the page header, and each family notice that lacks its icon or body
# or whose icon is not beside its text.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const apart = [...document.querySelectorAll('.backup-page :is('
    + '.notice-info, .notice-success, .notice-warning, .notice-danger)')]
    .filter((n) => n.checkVisibility())
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon');
      const body = n.querySelector(':scope > .notice-body');
      if (!icon || !body) return true;
      const i = icon.getBoundingClientRect();
      const b = body.getBoundingClientRect();
      return !(i.right <= b.left && i.top < b.bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    about: header.nextElementSibling?.matches('details[data-about-page]') ?? false,
    apart,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_backup_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit and UI-A-002 on the converted base: no classic sheet,
    nothing past the page column, no axe violation, the base's heading with
    Restore review's About panel after it (or after the error summary a
    refused paste or code puts between them; the key page has none, #3196),
    each notice with its icon beside its text."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    heading, words = PAGES[path]
    summary = page.locator("main .page > [data-error-summary]").count() > 0
    assert page.evaluate(LAYOUT) == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": heading,
        "about": heading == REVIEW and not summary,
        "apart": [],
    }
    assert words in page.locator(".backup-page").inner_text()
    assert axe_violations(page, axe_source) == []
    assert problems == []


# The space under each disclosure's summary, every disclosure opened.
SUMMARY_GAPS = """() => Object.fromEntries(
  [...document.querySelectorAll('.backup-page .backup-key-disclosure')].map((part) => {
    part.open = true;
    const summary = part.querySelector(':scope > summary');
    const below = summary.nextElementSibling.getBoundingClientRect().top;
    return [summary.textContent.trim(), below - summary.getBoundingClientRect().bottom];
  }))"""


@pytest.mark.parametrize("width", [320, 1366])
def test_each_disclosure_keeps_a_gap_under_its_summary(page, component_origin, width):
    """Opened, each disclosure's first part starts the same 12 px (--s3) under
    its summary, whether that part is a bare list or the computer choice."""
    open_page(page, component_origin, keys.BACKUP_KEY, width=width)
    styled(page)
    assert page.evaluate(SUMMARY_GAPS) == {
        "Before you replace the key": pytest.approx(12, abs=0.5),
        "Make a new key pair on your own computer": pytest.approx(12, abs=0.5),
    }


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", [restore.GROUP_PREVIEW, restore.RESEND_PREVIEW])
def test_a_previews_confirm_button_clears_the_help_above_it(
    page, component_origin, path, width
):
    """The shared held-email preview keeps 12 px (--s3) between its note's
    help and the confirm button, so the two never touch."""
    open_page(page, component_origin, path, width=width)
    styled(page)
    gap = page.locator("#restore-evidence-help").evaluate(
        "help => help.nextElementSibling.getBoundingClientRect().top"
        " - help.getBoundingClientRect().bottom"
    )
    assert gap == pytest.approx(12, abs=0.5)


# The room a part takes, whether or not it is drawn.
HEIGHT = "node => node.getBoundingClientRect().height"


@pytest.mark.parametrize("width", [320, 1366])
def test_the_key_pages_reserved_parts_keep_their_room(page, component_origin, width):
    """On the family base the New public key's and the code's error lines are
    as tall empty as with a refusal, and the hidden Clear the field keeps its
    place without showing (UI-R-011)."""
    open_page(page, component_origin, keys.BACKUP_KEY, width=width)
    styled(page)
    clear = page.locator(".backup-key-clear")
    assert clear.get_attribute("hidden") is not None
    assert clear.evaluate(HEIGHT) >= 24 and not clear.is_visible()
    empty = page.locator("#backup-key-form .field-error-line").evaluate(HEIGHT)
    open_page(page, component_origin, keys.BACKUP_KEY_REFUSED, width=width)
    styled(page)
    line = page.locator("#backup-key-form .field-error-line")
    assert line.evaluate(HEIGHT) == empty > 0
    open_page(page, component_origin, keys.BACKUP_KEY_PROOF, width=width)
    styled(page)
    empty = page.locator("#backup-key-proof .field-error-line").evaluate(HEIGHT)
    open_page(page, component_origin, keys.BACKUP_KEY_EXPIRED, width=width)
    styled(page)
    line = page.locator("#backup-key-proof .field-error-line")
    assert line.evaluate(HEIGHT) == empty > 0
