"""The Mail pages on the converted base (A5m of #2420).

Pause and resume mail, the Mail queue (with Stop this send and Send to the
rest), Family email history, Family portal availability and Families on the
form now (#2766), Sent mail (with its bulk bar), Mail message, Refused
addresses, Refused address and Held emails (#2770), and Report emails, a
report send's saved copy and its saved request (#2771), stand on
admin-page.html in the family look. Each state here loads
no ui-v1.css, fits 1366 and 320 px with no sideways page scroll (UI-R-030),
passes axe in light and dark (UI-A-002), and keeps the heading the base
draws with its About panel first after it. Their behaviour (previews,
Confirm, Stop this send and Send to the rest in place, polls and re-reads,
filters, bulk actions, answers, clearance and held-email decisions) is in
their own browser tests (test_send_progress.py, test_delivery_pause.py,
test_auto_refresh.py, test_sent_mail_filters.py, test_outgoing_mail.py,
test_delivery_outcome.py, test_refused_addresses.py, test_held_emails.py,
test_report_emails_page.py, test_report_email_preview.py,
test_report_email_test.py, test_report_email_copy.py) and the database
tests, unchanged. A saved copy's email as it was sent stays light in
either scheme, as a recipient reads it.
"""

import pytest

from .delivery_components import BULK_ACTION, CLEARED
from .held_emails_components import PAGE as HELD
from .held_emails_components import PREVIEW as HELD_PREVIEW
from .held_emails_components import SIGNED_OUT as HELD_REFUSED
from .report_email_copy_components import ITEM as COPY_ITEM
from .report_email_copy_components import PAGE as COPY
from .report_email_copy_components import STAFF as COPY_STAFF
from .report_emails_components import PAGE as REPORTS
from .report_emails_components import STAFF as REPORTS_STAFF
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
    "/deliveries-names": "Sent mail",
    "/deliveries-holds": "Sent mail",
    BULK_ACTION: "Sent mail",
    BULK_ACTION + "-result": "Sent mail",
    "/delivery": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-failed": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-unknown-paused": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-note-only": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-bounce-unavailable": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-cancelled": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-sending": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-delivered-refused": "Initial invitation to Castellanos, Maximiliana",
    "/delivery-refusals": "Refused addresses",
    "/delivery-refusal": "Refused address",
    "/delivery-refusal-busy": "Refused address",
    "/delivery-refusal-long": "Refused address",
    CLEARED: "Refused address",
    HELD: "Held emails",
    HELD_PREVIEW: "Held emails",
    HELD_REFUSED: "Held emails",
    REPORTS: "Report emails",
    REPORTS_STAFF: "Report emails",
    COPY: "Daily report — October 8, 2054",
    COPY_STAFF: "Daily report — October 8, 2054",
    COPY_ITEM: "Saved request",
}

# The page's own layout: whether ui-v1.css is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# (outside a table's own scroll region and a saved copy's email, which
# scrolls in its own box; a chart's drawing is clipped to its svg, which
# is checked), what follows the page header, and each family
# notice whose icon is not beside its text.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden')
      && !el.parentElement.closest('.report-email-copy'))
    .filter((el) => !(el.closest('svg') && el.tagName.toLowerCase() !== 'svg'))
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


# A saved copy holds the email as it was sent, whose inline styles the
# page's style policy drops (#1946): each refusal is a console error there,
# by design; every engine's words for it name style-src. Each refusal is
# also recorded from the start of the page's load, with whether its element
# is inside the email, so a refusal anywhere else still fails.
EMAIL_STYLES = "style-src"
EMAIL_PAGES = {COPY, COPY_STAFF}
RECORD_REFUSALS = """
window.pkRefusals = [];
document.addEventListener('securitypolicyviolation', (event) => {
  const target = event.target;
  window.pkRefusals.push({
    directive: event.violatedDirective,
    email: target instanceof Element && target.closest('.report-email-copy') !== null,
  });
}, true);
"""


def check_refusals(page, path, problems):
    """Every refusal of the page's style policy is of an inline style inside
    a saved copy's email, which only the saved copy has; the console errors
    they print are dropped there, and no more of them than there are such
    refusals. Returns the page's other problems."""
    refusals = page.evaluate("window.pkRefusals")
    assert [
        refusal
        for refusal in refusals
        if not (refusal["email"] and refusal["directive"].startswith("style-src"))
    ] == []
    if path not in EMAIL_PAGES:
        assert refusals == []
        return problems
    assert refusals
    styles = [text for text in problems if EMAIL_STYLES in text]
    assert len(styles) <= len(refusals)
    return [text for text in problems if EMAIL_STYLES not in text]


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
    page.add_init_script(RECORD_REFUSALS)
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
    assert check_refusals(page, path, problems) == []


# The email's background and text colour beside the family's light surface
# and text, resolved in a probe that keeps the light scheme, so the email
# is compared with what a recipient sees.
EMAIL_LOOK = """(email) => {
    const probe = document.createElement("div");
    probe.style.setProperty("color-scheme", "light");
    probe.style.setProperty("background-color", "var(--surface)");
    probe.style.setProperty("color", "var(--text)");
    document.querySelector("main .page").append(probe);
    const read = (node) => {
        const style = getComputedStyle(node);
        return [style.backgroundColor, style.color];
    };
    const light = read(probe);
    probe.remove();
    return [read(email), light, getComputedStyle(email).colorScheme];
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_a_saved_copys_email_stays_light(
    page, component_origin, axe_source, width, scheme
):
    """Show the email as it was sent opens the email in the light scheme
    in either page scheme (#2771), as a recipient reads it, inside the page
    column, axe-clean."""
    open_page(page, component_origin, COPY, width=width, scheme=scheme)
    page.locator("[data-copy-email] > summary").click()
    email = page.locator("[data-copy-email] .report-email-copy")
    email.wait_for()
    look, light, color_scheme = email.evaluate(EMAIL_LOOK)
    assert color_scheme == "light"
    assert look == light
    assert page.evaluate(LAYOUT)["sideways"] is False
    assert page.evaluate(LAYOUT)["past"] == []
    assert axe_violations(page, axe_source) == []


# Report emails' own table: whether it scrolls in its region, and each word
# of a report's name, schedule and recipients drawn on more than one line,
# but for an email address, which alone may break anywhere rather than
# widen the table.
REPORT_TABLE = """() => {
  const region = document.querySelector('#report-emails-table .table-scroll');
  const cells = document.querySelectorAll(
    '.report-email-table > tbody > tr:not(.report-sends-row) > :nth-child(-n+3)');
  const broken = [];
  for (const cell of cells) {
    const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      for (const match of node.data.matchAll(/\\S+/g)) {
        const range = document.createRange();
        range.setStart(node, match.index);
        range.setEnd(node, match.index + match[0].length);
        const tops = [...range.getClientRects()].map((r) => Math.round(r.top));
        const lines = new Set(tops);
        if (lines.size > 1 && !match[0].includes('@')) broken.push(match[0]);
      }
    }
  }
  return {scrolls: region.scrollWidth > region.clientWidth, broken};
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366, 1440])
def test_report_emails_table_keeps_words_whole(page, component_origin, width, scheme):
    """Report emails' table (#2771) breaks no report's name, schedule or
    recipients inside a word ("Weekl" / "y report"), but a long outside
    address may break rather than widen it; at 1366 and 1440 px its seven
    columns and six row actions fit without scrolling, and at 320 px it
    scrolls in its own region, never the page (UI-R-030)."""
    open_page(page, component_origin, REPORTS, width=width, scheme=scheme)
    table = page.evaluate(REPORT_TABLE)
    assert table == {"scrolls": width == 320, "broken": []}
    assert page.evaluate(LAYOUT)["sideways"] is False
